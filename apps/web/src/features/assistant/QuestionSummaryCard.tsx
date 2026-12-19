import "./question-answer.css";
import type { DecisionRecord, DecisionStatus } from "./decisionTypes.ts";
import type { Translate } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import { defaultTranslate } from "./assistantTranslate.ts";
import { CanvasIcon } from "../canvas/CanvasIcon.tsx";
import {
  formatAnsweredValue,
  formatContinuationError,
  formatOrderedOptionsSummary,
} from "./questionAnswerDrafts.ts";

const DECISION_STATUS_KEY: Record<
  Exclude<DecisionStatus, "waiting_input">,
  MessageKey
> = {
  answer_saved: "assistant.question.status.answerSaved",
  resuming: "assistant.question.status.resuming",
  completed: "assistant.question.status.completed",
  invalidated: "assistant.question.status.invalidated",
  resume_failed: "assistant.question.status.resumeFailed",
  status_unknown: "assistant.question.status.statusUnknown",
};

export function QuestionSummaryCard({
  decision,
  expanded = false,
  busy = false,
  conflictNotice = false,
  onToggleExpand,
  onContinue,
  t = defaultTranslate,
}: {
  decision: DecisionRecord;
  expanded?: boolean;
  busy?: boolean;
  conflictNotice?: boolean;
  onToggleExpand?: (requestId: string) => void;
  onContinue?: (continuationId: string) => void;
  t?: Translate;
}) {
  if (decision.status === "waiting_input") {
    const canReopen = !expanded && Boolean(onToggleExpand);
    if (canReopen) {
      return (
        <button
          type="button"
          className="cw-question-inline-status is-waiting is-reopenable"
          data-question-summary-card={decision.requestId}
          data-decision-status={decision.status}
          onClick={() => onToggleExpand?.(decision.requestId)}
        >
          <CanvasIcon name="sliders" size={14} />
          <span>{t("assistant.question.waitingForAnswer")}</span>
          <span className="cw-question-reopen-pill">
            {t("assistant.question.reopenCard")}
          </span>
        </button>
      );
    }
    return (
      <div
        className="cw-question-inline-status is-waiting"
        data-question-summary-card={decision.requestId}
        data-decision-status={decision.status}
        role="status"
      >
        <CanvasIcon name="sliders" size={14} />
        <span>{t("assistant.question.waitingForAnswer")}</span>
      </div>
    );
  }

  const answersByQuestion = new Map(
    (decision.answers ?? []).map((item) => [item.questionId, item]),
  );

  return (
    <section
      className={`cw-question-summary-card is-${decision.status}`}
      data-question-summary-card={decision.requestId}
      data-decision-status={decision.status}
      role="region"
    >
      <header className="cw-question-summary-header">
        <span className="cw-question-summary-status">
          <CanvasIcon
            name={decision.status === "completed" ? "check" : "sliders"}
            size={14}
          />
          <span>{t(DECISION_STATUS_KEY[decision.status])}</span>
        </span>
      </header>

      <div className="cw-question-summary-items">
        {decision.questions.map((question) => {
          const answer = answersByQuestion.get(question.id);
          const answered = formatAnsweredValue(question, answer, t);
          return (
            <div
              key={question.id}
              className="cw-question-summary-item"
              data-question-id={question.id}
            >
              <div className="cw-question-summary-title">
                <span>{question.question}</span>
                {question.required === false && (
                  <small className="cw-question-optional-badge">
                    {t("assistant.question.optionalBadge")}
                  </small>
                )}
              </div>
              {answer ? (
                <div
                  className="cw-question-summary-answer"
                  data-answer-source={answer.source}
                >
                  {answered.tag && (
                    <span className="cw-question-answer-tag">
                      {answered.tag}
                    </span>
                  )}
                  <strong className="cw-question-answer-value">
                    {answered.text}
                  </strong>
                </div>
              ) : (
                <div
                  className="cw-question-summary-options"
                  data-question-options-preview
                >
                  {formatOrderedOptionsSummary(question, t)}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {conflictNotice && (
        <p className="cw-question-summary-notice is-conflict" role="status">
          {t("assistant.question.conflictNotice")}
        </p>
      )}
      {decision.status === "invalidated" && (
        <p className="cw-question-summary-notice is-invalidated" role="status">
          {t("assistant.question.invalidatedNotice")}
        </p>
      )}
      {decision.status === "status_unknown" && (
        <p className="cw-question-summary-notice is-unknown" role="status">
          {t("assistant.question.statusUnknownNotice")}
        </p>
      )}
      {decision.status === "resume_failed" && (
        <p className="cw-question-summary-notice is-error" role="alert">
          {formatContinuationError(decision, t)}
        </p>
      )}

      {(decision.status === "answer_saved" ||
        decision.status === "resume_failed") &&
        decision.continuationId &&
        onContinue && (
          <div className="cw-question-summary-actions">
            <button
              type="button"
              className="cw-question-continue-button"
              disabled={busy}
              onClick={() => onContinue(decision.continuationId!)}
            >
              {decision.status === "resume_failed"
                ? t("assistant.question.retryContinue")
                : t("assistant.question.continue")}
            </button>
          </div>
        )}
    </section>
  );
}
