import type { AgentRuntime } from "../../backend/chat.ts";

export type InteractionMode = "auto" | "ask";

export interface DecisionOption {
  id: string;
  label: string;
  impact: string;
}

export interface DecisionQuestion {
  id: string;
  question: string;
  multiSelect?: boolean;
  required?: boolean;
  defaultOptionIds?: string[];
  defaultText?: string | null;
  options: DecisionOption[];
}

export type AnswerSource = "options" | "custom" | "default";

export interface DecisionAnswer {
  questionId: string;
  source: AnswerSource;
  selectedOptionIds: string[];
  selectedLabels?: string[];
  customText?: string | null;
  displayText?: string;
}

export type DecisionStatus =
  | "waiting_input"
  | "answer_saved"
  | "resuming"
  | "completed"
  | "invalidated"
  | "resume_failed"
  | "status_unknown";

export interface DecisionRecord {
  requestId: string;
  requestFingerprint?: string;
  callId?: string;
  taskId: string;
  conversationId: string;
  turnId: string;
  messageId: string;
  stage: string;
  planRevision: number;
  questions: DecisionQuestion[];
  relatedVersions?: { objectType: string; id: string; revision: number; fingerprint?: string | null }[];
  status: DecisionStatus;
  answers?: DecisionAnswer[] | null;
  answerFingerprint?: string | null;
  continuationId?: string | null;
  error?: string | null;
  errorCode?: string | null;
}

export interface PlanStep {
  kind?: "write" | "read" | "inspection";
  id: string;
  content: string;
  status: "pending" | "in_progress" | "completed" | "failed";
  operationId?: string;
}

export interface PlanAdjustment {
  prompt: string;
  steps: { kind: NonNullable<PlanStep["kind"]>; content: string }[];
  retainStepIds: string[];
  expectedTurnId?: string;
}

export interface PlanRecord {
  relatedVersions?: DecisionRecord["relatedVersions"];
  revision: number;
  summary: string;
  steps: PlanStep[];
  updatedAtTurnId: string;
  modelAuthored?: boolean;
}

export type TaskStage =
  | "running"
  | "planning"
  | "waiting_input"
  | "answer_saved"
  | "resuming"
  | "waiting_confirmation"
  | "executing"
  | "waiting_jobs"
  | "execution_failed"
  | "completed"
  | "interrupted"
  | "status_unknown";

export interface DecisionTask {
  taskId: string;
  conversationId: string;
  mode: InteractionMode;
  runtime: AgentRuntime;
  planOnly?: boolean;
  stage: TaskStage;
  planRevision: number;
  plan?: PlanRecord | null;
  confirmedPlanRevision?: number | null;
  executionContinuationId?: string | null;
  activeDecisionId?: string | null;
  pendingContinuationId?: string | null;
  segmentTurnIds: string[];
  acceptedReceipts?: { callId: string; status: string; retryable?: boolean }[];
  pendingWrites?: { callId: string }[];
  latestTurnId?: string;
  referencedAssetIds?: string[];
  previousPlanInputs?: unknown[];
  error?: string | null;
  errorCode?: string | null;
}

export interface DecisionAnswerSubmissionItem {
  questionId: string;
  source: AnswerSource;
  selectedOptionIds: string[];
  customText?: string | null;
}
