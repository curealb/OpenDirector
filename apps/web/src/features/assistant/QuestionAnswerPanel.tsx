import "./question-answer.css";
import { useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import type {
  DecisionAnswerSubmissionItem,
  DecisionRecord,
} from "./decisionTypes.ts";
import type { Translate } from "../../i18n/I18nProvider.tsx";
import { defaultTranslate } from "./assistantTranslate.ts";
import { RULE_FACTS } from "../../contracts/ruleFacts.generated.ts";
import { CanvasIcon } from "../canvas/CanvasIcon.tsx";
import {
  applyCustomAnswerText,
  applyOptionSelection,
  applyQuestionDefault,
  buildSubmissionAnswers,
  canUseQuestionDefault,
  customAnswerTooLong,
  effectiveQuestionDraftItem,
  isQuestionAnswered,
  resolveNextAnswerAction,
  shouldShowQuestionSubmit,
  type QuestionAnswerDraftItem,
  type QuestionGroupDraft,
} from "./questionAnswerDrafts.ts";

export function QuestionAnswerPanel({
  decision,
  draft,
  activeIndex,
  submitting = false,
  disabled = false,
  onChangeIndex,
  onUpdateDraft,
  onSubmit,
  onDefer,
  onEditCustomInComposer,
  t = defaultTranslate,
}: {
  decision: DecisionRecord;
  draft: QuestionGroupDraft;
  activeIndex: number;
  submitting?: boolean;
  disabled?: boolean;
  onChangeIndex: (index: number) => void;
  onUpdateDraft: (
    questionId: string,
    updater: (
      current: QuestionAnswerDraftItem | undefined,
    ) => QuestionAnswerDraftItem,
  ) => QuestionGroupDraft;
  onSubmit: (
    requestId: string,
    answers: DecisionAnswerSubmissionItem[],
  ) => Promise<void> | void;
  onDefer: () => void;
  onEditCustomInComposer?: (questionId: string, text: string) => void;
  t?: Translate;
}) {
  const { requestId, questions } = decision;
  const safeIndex = Math.max(0, Math.min(activeIndex, questions.length - 1));
  const currentQuestion = questions[safeIndex];
  const rawDraft = currentQuestion && Object.hasOwn(draft, currentQuestion.id)
    ? draft[currentQuestion.id]
    : undefined;
  const currentDraft = effectiveQuestionDraftItem(currentQuestion, rawDraft);
  const selectedIds = currentDraft.source === "options" || currentDraft.source === "default"
    ? currentDraft.selectedOptionIds
    : [];
  const defaultText = currentDraft.source === "default" ? currentDraft.customText : "";
  const defaultTextRef = useRef<HTMLDivElement>(null);
  const panelRef = useRef<HTMLElement>(null);
  const pendingFocus = useRef<{ requestId: string; index: number } | null>(null);
  const optionRefs = useRef<Array<HTMLButtonElement | null>>([]);

  const defaultHighlightIndex = () => {
    if (!currentQuestion) return 0;
    if (selectedIds.length > 0) {
      const idx = currentQuestion.options.findIndex(
        (opt) => opt.id === selectedIds[0],
      );
      if (idx >= 0) return idx;
    }
    return currentDraft.source === "custom" || defaultText ? -1 : 0;
  };
  const [highlightedIndex, setHighlightedIndex] = useState(
    defaultHighlightIndex,
  );

  useLayoutEffect(() => {
    if (!selectedIds.length) return;
    const selected = optionRefs.current[defaultHighlightIndex()];
    const list = selected?.parentElement;
    if (!selected || !list || list.scrollHeight <= list.clientHeight) return;

    const row = selected.getBoundingClientRect();
    const bounds = list.getBoundingClientRect();
    if (row.top < bounds.top || row.bottom > bounds.bottom) {
      list.scrollTop += row.top - bounds.top;
    }
  }, [requestId, safeIndex, currentQuestion?.id]);

  useLayoutEffect(() => {
    const highlighted = defaultHighlightIndex();
    setHighlightedIndex(highlighted);

    const pending = pendingFocus.current;
    if (!pending || pending.requestId !== requestId || pending.index !== safeIndex) return;
    pendingFocus.current = null;

    const panel = panelRef.current;
    const active = panel?.ownerDocument.activeElement;
    if (panel && (active === panel.ownerDocument.body || panel.contains(active ?? null))) {
      const target = defaultTextRef.current ?? optionRefs.current[Math.max(0, highlighted)];
      target?.focus();
    }
  }, [requestId, safeIndex, currentQuestion?.id, currentDraft.source]);

  function changeQuestion(index: number) {
    if (index === safeIndex) return;
    pendingFocus.current = { requestId, index };
    onChangeIndex(index);
  }

  if (!currentQuestion) return null;

  const hasDefault = canUseQuestionDefault(currentQuestion);
  const recommendedSuffix = t("assistant.question.recommendedSuffix");
  const submissionPayload = buildSubmissionAnswers(questions, draft);
  const canSubmit = Boolean(submissionPayload) && !submitting && !disabled;
  const tooLong = currentDraft.source === "custom" && customAnswerTooLong(currentDraft.customText);
  const currentAnswered = isQuestionAnswered(currentQuestion, rawDraft);
  const hasTypedComposerCustom =
    (rawDraft?.composerText ?? "").trim().length > 0;
  const hasSavedCustom =
    currentDraft.source === "custom" &&
    currentDraft.customText.trim().length > 0 &&
    !hasTypedComposerCustom;
  const showNextButton =
    (Boolean(currentQuestion.multiSelect) ||
      currentDraft.source === "custom") &&
    safeIndex < questions.length - 1;
  const showSubmitButton = shouldShowQuestionSubmit(
    questions,
    draft,
    safeIndex,
  );
  const showFooter = hasDefault || showNextButton || showSubmitButton;

  const advanceOrSubmit = (nextDraft: QuestionGroupDraft) => {
    const action = resolveNextAnswerAction(questions, nextDraft, safeIndex);
    if (!action) return;
    if ("nextIndex" in action) changeQuestion(action.nextIndex);
    else void onSubmit(requestId, action.answers);
  };

  const handleOptionClick = (optionId: string, index: number) => {
    setHighlightedIndex(index);
    const isMulti = Boolean(currentQuestion.multiSelect);
    const nextDraft = onUpdateDraft(currentQuestion.id, (prev) =>
      applyOptionSelection(effectiveQuestionDraftItem(currentQuestion, prev), optionId, isMulti),
    );
    if (!isMulti) advanceOrSubmit(nextDraft);
  };

  const handleSkip = () => {
    advanceOrSubmit(
      onUpdateDraft(currentQuestion.id, () =>
        applyQuestionDefault(currentQuestion),
      ),
    );
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (submitting || disabled) return;

    if (
      event.target instanceof HTMLInputElement ||
      event.target instanceof HTMLTextAreaElement ||
      (event.target instanceof HTMLElement && event.target.isContentEditable)
    )
      return;
    if (event.repeat && event.key === "Enter") {
      event.preventDefault();
      return;
    }
    const count = currentQuestion.options.length;
    if (!count) return;
    const delta =
      event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
    if (delta !== 0) {
      event.preventDefault();
      const focusedIndex = optionRefs.current.findIndex((option) => option === event.target);
      const startIndex = focusedIndex >= 0 ? focusedIndex : highlightedIndex;
      const nextIndex = startIndex < 0 && delta < 0 ? count - 1 : (startIndex + delta + count) % count;
      setHighlightedIndex(nextIndex);
      optionRefs.current[nextIndex]?.focus();
    } else if (
      !event.repeat &&
      !event.altKey &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing &&
      !currentQuestion.multiSelect &&
      event.key >= "1" &&
      event.key <= String(Math.min(9, count))
    ) {
      const idx = Number(event.key) - 1;
      const option = currentQuestion.options[idx];
      if (option) {
        event.preventDefault();
        handleOptionClick(option.id, idx);
      }
    }
  };

  return (
    <section
      ref={panelRef}
      className="cw-question-answer-panel"
      data-question-answer-panel={requestId}
      aria-label={t("assistant.question.panelAria")}
      onKeyDown={handleKeyDown}
    >
      <header className="cw-question-answer-header">
        <div className="cw-question-prompt-line">
          <strong>{currentQuestion.question}</strong>
          {currentQuestion.multiSelect && (
            <span className="cw-question-optional-badge">
              {t("assistant.question.multiSelectBadge")}
            </span>
          )}
          {currentQuestion.required === false && (
            <span className="cw-question-optional-badge">
              {t("assistant.question.optionalBadge")}
            </span>
          )}
        </div>

        <div className="cw-question-header-controls">
          {questions.length > 1 && (
            <div className="cw-question-pager">
              <button
                type="button"
                className="cw-question-pager-btn"
                data-question-prev-button
                aria-label={t("assistant.question.prevQuestion")}
                title={t("assistant.question.prevQuestion")}
                disabled={submitting || disabled || safeIndex === 0}
                onClick={() => changeQuestion(safeIndex - 1)}
              >
                <CanvasIcon name="chevronLeft" size={14} />
              </button>
              <span className="cw-question-pager-count">
                {t("assistant.question.stepOf", {
                  current: safeIndex + 1,
                  total: questions.length,
                })}
              </span>
              <button
                type="button"
                className="cw-question-pager-btn"
                data-question-next-button
                aria-label={t("assistant.question.nextQuestion")}
                title={t("assistant.question.nextQuestion")}
                disabled={
                  submitting || disabled || safeIndex >= questions.length - 1
                }
                onClick={() => changeQuestion(safeIndex + 1)}
              >
                <CanvasIcon name="chevronRight" size={14} />
              </button>
            </div>
          )}
          <button
            type="button"
            className="cw-question-close-btn"
            data-question-defer-button
            aria-label={t("assistant.question.answerLater")}
            title={t("assistant.question.answerLater")}
            disabled={submitting || disabled}
            onClick={onDefer}
          >
            <CanvasIcon name="close" size={15} />
          </button>
        </div>
      </header>

      <div
        className="cw-question-answer-body"
        data-active-question-id={currentQuestion.id}
      >
        <div
          className="cw-question-options-list"
          role={currentQuestion.multiSelect ? "group" : "radiogroup"}
          aria-label={currentQuestion.question}
        >
          {currentQuestion.options.map((option, index) => {
            const isSelected = selectedIds.includes(option.id);
            const isHighlighted =
              !hasSavedCustom &&
              !hasTypedComposerCustom &&
              highlightedIndex === index;
            const showActiveBadge =
              isSelected || (!currentQuestion.multiSelect && isHighlighted);
            return (
              <button
                key={option.id}
                ref={(el) => {
                  optionRefs.current[index] = el;
                }}
                type="button"
                role={currentQuestion.multiSelect ? "checkbox" : "radio"}
                aria-checked={isSelected}
                data-question-option={option.id}
                disabled={submitting || disabled}
                className={`cw-question-option-item${isSelected ? " is-selected" : ""}${isHighlighted ? " is-highlighted" : ""}`}
                onMouseEnter={() => setHighlightedIndex(index)}
                onFocus={() => setHighlightedIndex(index)}
                onClick={() => handleOptionClick(option.id, index)}
              >
                <span
                  className={`cw-question-option-num${showActiveBadge ? " is-active" : ""}`}
                  aria-hidden="true"
                >
                  {index + 1}
                </span>
                <span className="cw-question-option-copy">
                  <span className="cw-question-option-label">
                    {option.label}
                    {index === 0 ? recommendedSuffix : ""}
                  </span>
                  <span className="cw-question-option-impact">
                    {option.impact}
                  </span>
                </span>
                <span className="cw-question-option-arrow" aria-hidden="true">
                  {isSelected ? (
                    <CanvasIcon name="check" size={15} />
                  ) : !currentQuestion.multiSelect && isHighlighted ? (
                    <CanvasIcon name="arrowRight" size={16} />
                  ) : null}
                </span>
              </button>
            );
          })}

          {hasSavedCustom && onEditCustomInComposer && (
            <button
              type="button"
              className="cw-question-option-item is-selected is-custom-saved"
              data-active-answer-source="custom"
              disabled={submitting || disabled}
              onClick={() =>
                onEditCustomInComposer(
                  currentQuestion.id,
                  currentDraft.customText,
                )
              }
            >
              <span
                className="cw-question-option-num is-active"
                aria-hidden="true"
              >
                <CanvasIcon name="pencil" size={12} />
              </span>
              <span className="cw-question-option-copy">
                <span className="cw-question-option-label">
                  {currentDraft.customText}
                </span>
                <span className="cw-question-option-impact">
                  {t("assistant.question.editCustomAnswer")}
                </span>
              </span>
              <span className="cw-question-option-arrow" aria-hidden="true">
                <CanvasIcon name="arrowRight" size={16} />
              </span>
            </button>
          )}
        </div>
        {defaultText && (
          <div className="cw-question-default-answer" ref={defaultTextRef} tabIndex={-1}>
            <span className="cw-question-option-num is-active" aria-hidden="true">
              <CanvasIcon name="check" size={14} />
            </span>
            <div className="cw-question-summary-answer">
              <strong className="cw-question-option-label">{defaultText}</strong>
              <span className="cw-question-answer-tag">{t("assistant.question.defaultAnswerTag")}</span>
            </div>
          </div>
        )}
        {!onEditCustomInComposer && (
          <textarea
            className="cw-question-custom-input"
            data-question-custom-input={currentQuestion.id}
            aria-invalid={tooLong || undefined}
            aria-label={t("assistant.question.customInputAria")}
            placeholder={t("assistant.question.customInputPlaceholder")}
            value={currentDraft.source === "default" ? "" : currentDraft.composerText || currentDraft.customText}
            rows={2}
            disabled={submitting || disabled}
            onChange={(event) => {
              const text = event.target.value;
              onUpdateDraft(currentQuestion.id, (current) =>
                applyCustomAnswerText(current, text),
              );
            }}
          />
        )}
        {tooLong && (
          <p className="cw-question-summary-notice is-error" role="alert">
            {t("assistant.question.customTooLong", { limit: RULE_FACTS.promptMaxLength })}
          </p>
        )}
      </div>

      {showFooter && (
        <footer className="cw-question-answer-footer">
          <div className="cw-question-answer-actions">
            {hasDefault && (
              <button
                type="button"
                className="cw-question-skip-button"
                data-question-default-button
                disabled={submitting || disabled}
                onClick={handleSkip}
              >
                {t("assistant.question.skip")}
              </button>
            )}
            {showNextButton && (
              <button
                type="button"
                className="cw-question-submit-button"
                disabled={!currentAnswered || submitting || disabled}
                onClick={() => changeQuestion(safeIndex + 1)}
              >
                {t("assistant.question.nextQuestion")}
              </button>
            )}
            {showSubmitButton && (
              <button
                type="button"
                className="cw-question-submit-button"
                data-question-submit-button
                disabled={!canSubmit}
                onClick={() => {
                  if (submissionPayload) {
                    void onSubmit(requestId, submissionPayload);
                  }
                }}
              >
                {submitting
                  ? t("assistant.question.submitting")
                  : t("assistant.question.submit")}
              </button>
            )}
          </div>
        </footer>
      )}
    </section>
  );
}
