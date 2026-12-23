import { useEffect, useState, useSyncExternalStore } from "react";
import { planMatchesDraft, type PlanDraft, type PlanDrafts } from "./planDrafts.ts";
import "./question-answer.css";
import { hasPlanWrites, planWriteCalls } from "./assistantActivity.ts";
import type { DecisionRecord, DecisionStatus, DecisionTask, PlanAdjustment, PlanRecord } from "./decisionTypes.ts";
import type { Translate } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import { defaultTranslate } from "./assistantTranslate.ts";
import { CanvasIcon } from "../canvas/CanvasIcon.tsx";
import {
  canUseQuestionDefault,
  formatAnsweredValue,
  formatContinuationError,
  formatOrderedOptionsSummary,
} from "./questionAnswerDrafts.ts";

const DECISION_STATUS_KEY: Record<DecisionStatus, MessageKey> = {
  waiting_input: "assistant.question.waitingForAnswer",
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
  if (decision.status === "waiting_input" && (expanded || onToggleExpand)) {
    if (!expanded) {
      return (
        <button
          type="button"
          className="cw-question-inline-status is-waiting is-reopenable"
          data-question-summary-card={decision.requestId}
          data-decision-status={decision.status}
          disabled={busy}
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
                {canUseQuestionDefault(question) && (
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

const PLAN_STAGE_KEY: Partial<Record<DecisionTask["stage"], MessageKey>> = {
  waiting_confirmation: "assistant.plan.waitingConfirmation",
  executing: "assistant.plan.executing",
  status_unknown: "assistant.plan.statusUnknown",
  waiting_jobs: "assistant.plan.waitingJobs",
  execution_failed: "assistant.plan.executionFailed",
};

export type AdjustPlan = (draft: PlanDraft, adjustment: PlanAdjustment) => Promise<void>;

function PlanRevisionEditor({ task, plan, context, busy, edit, drafts, save, cancel, t }: {
  task: DecisionTask;
  plan: PlanRecord;
  busy: boolean;
  context: string;
  edit?: PlanDraft;
  drafts: PlanDrafts;
  save?: AdjustPlan;
  cancel: () => void;
  t: Translate;
}) {
  const draft: PlanDraft = edit ?? {
    taskId: task.taskId, conversationId: task.conversationId, revision: plan.revision, context,
    prompt: plan.summary, steps: plan.steps.map(step => step.content), choices: {},
  };
  const { prompt: summary, steps: contents } = draft;
  const choices = draft.context === context ? draft.choices : {};
  const change = (fields: Partial<PlanDraft>) => drafts.replace(draft, { ...draft, context, choices, ...fields });
  const steps = plan.steps.map((step, index) => ({
    kind: step.kind ?? "write", content: contents[index].trim(),
  }));
  const expectedTurnId = task.stage === "planning" ? task.latestTurnId
    : task.stage === "answer_saved" ? task.pendingContinuationId : undefined;
  const retains = plan.steps.filter((_, index) => choices[index]?.action === "keep");
  const canKeep = (index: number) => {
    if (plan.steps[index].status === "failed") return false;
    const { content, kind } = steps[index];
    if (task.previousPlanInputs !== undefined && kind !== "write") return false;
    const matches = (item: { content: string; kind?: string }) =>
      item.content === content && (item.kind ?? "write") === kind;
    return matches(plan.steps[index]) && plan.steps.filter(matches).length === 1 && steps.filter(matches).length === 1;
  };
  const [acknowledged, setAcknowledged] = useState(false);
  const writes = planWriteCalls(task);
  const detached = [...writes.keys()].some((call) => !plan.steps.some((step) => call === `cli:${step.operationId}`));
  const needsChoice = plan.steps.map((step) =>
    step.status === "completed" || step.status === "in_progress" ||
    writes.has(`cli:${step.operationId}`));
  const ready = (!detached || acknowledged) && summary.trim() && steps.every((step, index) => {
    const choice = choices[index]?.action;
    return step.content && (!needsChoice[index] || choice === "redo" || (choice === "keep" && canKeep(index)));
  });
  const submit = () => save?.(draft, {
    prompt: summary.trim(), steps, retainStepIds: retains.map((step) => step.id),
    expectedTurnId: expectedTurnId ?? undefined,
  });
  return (
    <fieldset className="cw-plan-editor" disabled={busy}>
      <legend>{t("assistant.plan.reviewSteps")}</legend>
      {(detached || needsChoice.some(Boolean)) && <p>{t("assistant.plan.redoWarning")}</p>}
      {detached && (
        <label className="cw-plan-acknowledge">
          <input type="checkbox" checked={acknowledged}
            onChange={(event) => setAcknowledged(event.target.checked)} />
          {t("assistant.plan.detachedWrites")}
        </label>
      )}
      <label>{t("assistant.plan.summary")}
        <textarea value={summary} onChange={(event) => change({ prompt: event.target.value })} />
      </label>
      {plan.steps.map((step, index) => (
        <div key={step.id}>
          <label>
            {t("assistant.plan.editStep", { number: index + 1 })}
            <textarea
              readOnly={choices[index]?.action === "keep"}
              value={contents[index]}
              onChange={(event) => change({
                steps: contents.map((content, i) => i === index ? event.target.value : content),
              })}
            />
          </label>
          {needsChoice[index] && (
            <label>
              {t("assistant.plan.previousResult", { number: index + 1 })}
              <select value={choices[index]?.action ?? ""} onChange={event => {
                const { value } = event.target;
                if (value === "keep" || value === "redo")
                  change({ choices: { ...choices, [index]: { action: value, operationId: step.operationId } } });
              }}>
                <option value="" disabled>{t("assistant.plan.choose")}</option>
                <option value="keep" disabled={!canKeep(index)}>
                  {t("assistant.plan.keep")}
                </option>
                <option value="redo">{t("assistant.plan.redo")}</option>
              </select>
            </label>
          )}
        </div>
      ))}
      <div className="cw-plan-confirmation-actions">
        <button type="button" className="cw-plan-confirm-button" disabled={!save || !ready}
          onClick={submit}>{t("assistant.plan.saveRevision")}</button>
        <button type="button" className="cw-plan-adjust-button" onClick={cancel}>{t("common.cancel")}</button>
      </div>
    </fieldset>
  );
}

const noSubscription = () => () => {};

export function PlanConfirmationCard({
  task,
  drafts,
  busy = false,
  inputMissing = false,
  confirming = false,
  onConfirm,
  onAdjust,
  t = defaultTranslate,
}: {
  task: DecisionTask;
  drafts?: PlanDrafts;
  busy?: boolean;
  inputMissing?: boolean;
  confirming?: boolean;
  onConfirm?: (taskId: string, planRevision: number) => void;
  onAdjust?: AdjustPlan;
  t?: Translate;
}) {
  const snapshot = () => drafts?.get(task);
  const edits = useSyncExternalStore(drafts?.subscribe ?? noSubscription, snapshot, snapshot);
  const edit = edits?.find(item => item.revision === task.planRevision);
  const [editing, setEditing] = useState(false);
  const plan = task.plan;
  useEffect(() => {
    if (!plan) return;
    for (const draft of edits ?? []) {
      if (!draft.saving && planMatchesDraft(plan, draft)) drafts?.replace(draft);
    }
  }, [plan, drafts, edits]);
  if (!plan || plan.revision < 1 || plan.revision !== task.planRevision) return null;
  const writes = planWriteCalls(task);
  const steps = plan.steps.map(step => {
    const receipt = step.operationId && writes.get(`cli:${step.operationId}`);
    return step.status === "pending" && (receipt === "applied" || receipt === "noop")
      ? { ...step, status: "completed" as const } : step;
  });
  const isWaitingConfirm = task.stage === "waiting_confirmation";
  const disabled = busy || inputMissing || edit?.saving;
  const context = JSON.stringify([task.latestTurnId, task.pendingContinuationId, task.referencedAssetIds]);
  const pendingWrites = !!task.pendingWrites?.length;
  const executable = task.mode === "ask" && !task.planOnly && !pendingWrites;
  const canAdjust = executable && (
    task.stage === "execution_failed" ||
    (isWaitingConfirm && plan.modelAuthored === false) ||
    ((isWaitingConfirm || task.stage === "planning" || task.stage === "answer_saved") && hasPlanWrites(task)) ||
    (task.stage === "status_unknown" &&
      steps.some((step) => step.status === "completed")));
  const stageKey = isWaitingConfirm && task.planOnly ? "assistant.plan.reviewOnly"
    : isWaitingConfirm && pendingWrites ? "assistant.plan.statusUnknown"
    : PLAN_STAGE_KEY[task.stage];
  const statusLabel = stageKey ? t(stageKey)
    : task.confirmedPlanRevision !== plan.revision ? t("assistant.plan.draft")
    : task.stage === "completed" ? t("assistant.plan.completed")
    : t("assistant.plan.confirmed", { revision: plan.revision });

  return (
    <section
      className={`cw-plan-confirmation-card is-${task.stage}`}
      data-plan-confirmation-card={task.taskId}
      data-plan-revision={plan.revision}
    >
      <header className="cw-plan-confirmation-header">
        <span className="cw-plan-version-badge">
          <CanvasIcon name="sparkle" size={14} />
          <span>
            {t("assistant.plan.versionTitle", { revision: plan.revision })}
          </span>
        </span>
        <small className="cw-plan-stage-label">{statusLabel}</small>
      </header>

      <p className="cw-plan-confirmation-summary">{plan.summary}</p>
      {steps.length > 0 && (
        <ol className="cw-plan-confirmation-steps">
          {steps.map((step) => (
            <li key={step.id} data-status={step.status}>
              <small>{t(`assistant.plan.stepKind.${step.kind ?? "write"}`)}</small>
              {" "}{step.content}
              <span className="cw-plan-step-status">{t(`assistant.plan.stepStatus.${step.status}`)}</span>
            </li>
          ))}
        </ol>
      )}

      {edits?.map(draft => !draft.saving && draft.revision < plan.revision && (
        <div className="cw-plan-conflict" key={draft.revision}>
          <label>
            {t("assistant.plan.unsavedChanges", { revision: draft.revision })}
            <textarea readOnly rows={3}
              value={[draft.prompt, ...draft.steps].join("\n")} />
          </label>
          {Object.entries(draft.choices).map(([index, choice]) => (
            <small key={index}>
              {t("assistant.plan.previousResult", { number: Number(index) + 1 })}{" "}
              {t(choice.action === "keep" ? "assistant.plan.keep" : "assistant.plan.redo")}
            </small>
          ))}
          <button type="button" className="cw-plan-adjust-button" onClick={() => drafts?.replace(draft)}>
            {t("assistant.plan.discardChanges")}
          </button>
        </div>
      ))}
      {inputMissing && (canAdjust || (isWaitingConfirm && executable)) &&
        <p role="status">{t("assistant.plan.inputMissing")}</p>}
      {(editing || edit) && canAdjust && onAdjust && drafts ? (
        <PlanRevisionEditor key={context} task={task} plan={plan} context={context} edit={edit} drafts={drafts}
          busy={busy || !!edit?.saving} save={inputMissing ? undefined : onAdjust} t={t}
          cancel={() => { if (edit) drafts.replace(edit); setEditing(false); }} />
      ) : <div className="cw-plan-confirmation-actions">
        {isWaitingConfirm && executable && onConfirm && (
          <button
            type="button"
            className="cw-plan-confirm-button"
            data-confirm-plan-button
            disabled={disabled || confirming}
            onClick={() => onConfirm(task.taskId, plan.revision)}
          >
            {confirming
              ? t("assistant.plan.confirming")
              : t("assistant.plan.confirmAndExecute")}
          </button>
        )}
        {canAdjust && onAdjust && (
          <button
            type="button"
            className="cw-plan-adjust-button"
            data-adjust-plan-button
            disabled={disabled}
            onClick={() => setEditing(true)}
          >
            {t("assistant.plan.adjustPlan")}
          </button>
        )}
      </div>}
    </section>
  );
}
