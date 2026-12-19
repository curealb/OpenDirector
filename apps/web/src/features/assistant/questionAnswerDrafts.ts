import { RULE_FACTS } from "../../contracts/ruleFacts.generated.ts";
import type {
  AnswerSource,
  DecisionAnswerSubmissionItem,
  DecisionQuestion,
  DecisionRecord,
  DecisionAnswer,
} from "./decisionTypes.ts";
import type { Translate } from "../../i18n/I18nProvider.tsx";
import { defaultTranslate } from "./assistantTranslate.ts";

export function formatContinuationError(
  decision: Pick<DecisionRecord, "error" | "errorCode">,
  t: Translate = defaultTranslate,
): string {
  switch (decision.errorCode) {
    case "continuation_plan_missing":
      return t("assistant.question.continuationPlanMissing");
    case "continuation_resume_failed":
      return t("assistant.question.continuationResumeFailed");
    case "continuation_status_unknown":
      return t("assistant.question.statusUnknownNotice");
    default:
      return t("assistant.question.continuationFailed");
  }
}

export function formatOrderedOptionsSummary(
  question: DecisionQuestion,
  t: Translate = defaultTranslate,
): string {
  const recommended = t("assistant.question.recommendedSuffix");
  return question.options
    .map((option, index) =>
      index === 0 ? `${option.label}${recommended}` : option.label,
    )
    .join(" · ");
}

export function formatAnsweredValue(
  question: DecisionQuestion,
  answer: DecisionAnswer | undefined,
  t: Translate = defaultTranslate,
): { text: string; tag: string | null } {
  if (!answer) return { text: "", tag: null };
  if (answer.source === "custom") {
    return {
      text: answer.customText ?? answer.displayText ?? "",
      tag: t("assistant.question.customAnswerTag"),
    };
  }
  const byId = new Map(question.options.map((opt) => [opt.id, opt.label]));
  const labels =
    answer.selectedOptionIds
      ?.map((id) => byId.get(id))
      .filter((item): item is string => Boolean(item)) ?? [];
  const text =
    labels.length > 0
      ? labels.join(" · ")
      : (answer.displayText ?? answer.customText ?? "");
  return {
    text,
    tag:
      answer.source === "default"
        ? t("assistant.question.defaultAnswerTag")
        : null,
  };
}

export interface QuestionAnswerDraftItem {
  source: AnswerSource | null;
  selectedOptionIds: string[];
  customText: string;
  composerText?: string;
}

export type QuestionGroupDraft = Record<string, QuestionAnswerDraftItem>;

const memoryDrafts = new Map<string, QuestionGroupDraft>();

function storageKey(
  projectId: string,
  conversationId: string,
  requestId: string,
): string {
  return `opendirector.questionDraft.v1:${JSON.stringify([projectId, conversationId, requestId])}`;
}

export function emptyQuestionDraftItem(): QuestionAnswerDraftItem {
  return {
    source: null,
    selectedOptionIds: [],
    customText: "",
  };
}

function sessionStore(): Storage | null {
  try {
    return typeof sessionStorage !== "undefined" ? sessionStorage : null;
  } catch {
    return null;
  }
}

function isQuestionDraftItem(value: unknown): value is QuestionAnswerDraftItem {
  if (!value || typeof value !== "object") return false;
  const { source, selectedOptionIds, customText, composerText } =
    value as Partial<Record<keyof QuestionAnswerDraftItem, unknown>>;
  return (
    (source === null || source === "options" || source === "custom" || source === "default") &&
    Array.isArray(selectedOptionIds) &&
    selectedOptionIds.every((id) => typeof id === "string") &&
    typeof customText === "string" &&
    (composerText === undefined || typeof composerText === "string")
  );
}

export function readQuestionDraft(
  projectId: string,
  conversationId: string,
  requestId: string,
): QuestionGroupDraft {
  const key = storageKey(projectId, conversationId, requestId);
  const cached = memoryDrafts.get(key);
  if (cached) return cached;
  try {
    const raw = sessionStore()?.getItem(key);
    const parsed: unknown = raw ? JSON.parse(raw) : null;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      const draft = Object.fromEntries(
        Object.entries(parsed).filter(([, item]) => isQuestionDraftItem(item)),
      );
      memoryDrafts.set(key, draft);
      return draft;
    }
  } catch {
  }
  return {};
}

export function writeQuestionDraft(
  projectId: string,
  conversationId: string,
  requestId: string,
  draft: QuestionGroupDraft,
): void {
  const key = storageKey(projectId, conversationId, requestId);
  memoryDrafts.set(key, draft);
  try {
    sessionStore()?.setItem(key, JSON.stringify(draft));
  } catch {
  }
}

export function clearQuestionDraft(
  projectId: string,
  conversationId: string,
  requestId: string,
): void {
  const key = storageKey(projectId, conversationId, requestId);
  memoryDrafts.delete(key);
  try {
    sessionStore()?.removeItem(key);
  } catch {
  }
}

export function applyOptionSelection(
  current: QuestionAnswerDraftItem | undefined,
  optionId: string,
  multiSelect = false,
): QuestionAnswerDraftItem {
  const base = current ?? emptyQuestionDraftItem();
  if (!multiSelect) {
    return {
      source: "options",
      selectedOptionIds: [optionId],
      customText: "",
      composerText: "",
    };
  }
  const existing =
    (base.source === "options" || base.source === "default") && !(base.composerText ?? "").trim()
      ? base.selectedOptionIds
      : [];
  const nextIds = existing.includes(optionId)
    ? existing.filter((id) => id !== optionId)
    : [...existing, optionId];
  return {
    source: nextIds.length > 0 ? "options" : null,
    selectedOptionIds: nextIds,
    customText: "",
    composerText: "",
  };
}

export function applyCustomAnswerText(
  _current: QuestionAnswerDraftItem | undefined,
  text: string,
): QuestionAnswerDraftItem {
  const trimmed = text.trim();

  return {
    source: trimmed.length > 0 ? "custom" : null,
    selectedOptionIds: [],
    customText: text,
    composerText: "",
  };
}

export function applyComposerAnswerInput(
  _current: QuestionAnswerDraftItem | undefined,
  text: string,
): QuestionAnswerDraftItem {
  const trimmed = text.trim();
  return {
    source: trimmed.length > 0 ? "custom" : null,
    selectedOptionIds: [],
    customText: trimmed,
    composerText: text,
  };
}

export function customAnswerTooLong(text: string): boolean {
  const limit = RULE_FACTS.promptMaxLength;
  const trimmed = text.trim();
  if (trimmed.length <= limit) return false;
  let count = 0;
  for (const _character of trimmed) {
    if (++count > limit) return true;
  }
  return false;
}

export function effectiveQuestionDraftItem(
  question: DecisionQuestion | undefined,
  item: QuestionAnswerDraftItem | undefined,
): QuestionAnswerDraftItem {
  if (!question) return emptyQuestionDraftItem();
  if (!item) return applyQuestionDefault(question);
  const typed = (item.composerText ?? "").trim();
  if (typed.length > 0) {
    return {
      source: "custom",
      selectedOptionIds: [],
      customText: typed,
      composerText: item.composerText,
    };
  }
  if (item.source === "default") return applyQuestionDefault(question);
  if (item.source === "options") {
    const ids = item.selectedOptionIds;
    if (
      (!question.multiSelect && ids.length > 1) ||
      ids.some((id) => !question.options.some((option) => option.id === id))
    ) {
      return { ...item, selectedOptionIds: [] };
    }
    return { ...item, selectedOptionIds: [...new Set(ids)] };
  }
  return item;
}

export function canUseQuestionDefault(question: DecisionQuestion): boolean {
  return (
    question.required === false &&
    Boolean(
      (question.defaultOptionIds && question.defaultOptionIds.length > 0) ||
      (question.defaultText && question.defaultText.trim().length > 0),
    )
  );
}

export function applyQuestionDefault(
  question: DecisionQuestion,
): QuestionAnswerDraftItem {
  if (!canUseQuestionDefault(question)) return emptyQuestionDraftItem();
  return {
    source: "default",
    selectedOptionIds: [...(question.defaultOptionIds ?? [])],
    customText: question.defaultText ?? "",
    composerText: "",
  };
}

export function isQuestionAnswered(
  question: DecisionQuestion,
  item: QuestionAnswerDraftItem | undefined,
): boolean {
  const resolved = effectiveQuestionDraftItem(question, item);
  if (resolved.source === "custom")
    return resolved.customText.trim().length > 0 && !customAnswerTooLong(resolved.customText);
  if (resolved.source === "options")
    return resolved.selectedOptionIds.length > 0;
  return resolved.source === "default";
}

export function buildSubmissionAnswers(
  questions: DecisionQuestion[],
  draft: QuestionGroupDraft,
): DecisionAnswerSubmissionItem[] | null {
  const out: DecisionAnswerSubmissionItem[] = [];
  for (const question of questions) {
    const raw = Object.hasOwn(draft, question.id) ? draft[question.id] : undefined;
    if (!isQuestionAnswered(question, raw)) return null;
    const item = effectiveQuestionDraftItem(question, raw);
    if (item.source === "custom") {
      out.push({
        questionId: question.id,
        source: "custom",
        selectedOptionIds: [],
        customText: item.customText.trim(),
      });
    } else if (item.source === "options") {
      out.push({
        questionId: question.id,
        source: "options",
        selectedOptionIds: [...item.selectedOptionIds],
        customText: null,
      });
    } else {
      out.push({
        questionId: question.id,
        source: "default",
        selectedOptionIds: [],
        customText: null,
      });
    }
  }
  return out;
}

export function resolveNextAnswerAction(
  questions: DecisionQuestion[],
  draft: QuestionGroupDraft,
  currentIndex: number,
): { nextIndex: number } | { answers: DecisionAnswerSubmissionItem[] } | null {
  if (currentIndex < questions.length - 1)
    return { nextIndex: currentIndex + 1 };
  const answers = buildSubmissionAnswers(questions, draft);
  if (answers) return { answers };
  const unanswered = questions.findIndex(
    (q) => !isQuestionAnswered(q, Object.hasOwn(draft, q.id) ? draft[q.id] : undefined),
  );
  return unanswered >= 0 ? { nextIndex: unanswered } : null;
}

export function shouldShowQuestionSubmit(
  questions: DecisionQuestion[],
  draft: QuestionGroupDraft,
  activeIndex: number,
): boolean {
  const safeIndex = Math.min(activeIndex, Math.max(0, questions.length - 1));
  const currentQuestion = questions[safeIndex];
  if (!currentQuestion) return false;
  if (currentQuestion.multiSelect) return safeIndex === questions.length - 1;
  if (!buildSubmissionAnswers(questions, draft)) return false;
  const rawDraft = Object.hasOwn(draft, currentQuestion.id)
    ? draft[currentQuestion.id]
    : undefined;
  const currentDraft = effectiveQuestionDraftItem(currentQuestion, rawDraft);
  const hasTypedComposerCustom =
    (rawDraft?.composerText ?? "").trim().length > 0;
  const hasSavedCustom =
    currentDraft.source === "custom" &&
    currentDraft.customText.trim().length > 0 &&
    !hasTypedComposerCustom;
  return hasSavedCustom || hasTypedComposerCustom || questions.length > 1;
}
