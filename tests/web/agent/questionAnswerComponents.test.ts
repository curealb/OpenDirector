import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import test, { afterEach } from "node:test";
import { createElement, type ComponentProps } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import type { DecisionRecord, DecisionTask } from "../../../apps/web/src/features/assistant/decisionTypes.ts";
import {
  applyCustomAnswerText,
  applyOptionSelection,
  applyQuestionDefault,
  buildSubmissionAnswers,
  type QuestionGroupDraft,
} from "../../../apps/web/src/features/assistant/questionAnswerDrafts.ts";
import { setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";

const hooks = registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", shortCircuit: true, source: "" };
    if (!url.endsWith(".tsx")) return nextLoad(url, context);
    return {
      format: "module",
      shortCircuit: true,
      source: ts.transpileModule(readFileSync(new URL(url), "utf8"), {
        compilerOptions: {
          jsx: ts.JsxEmit.ReactJSX,
          module: ts.ModuleKind.ESNext,
          target: ts.ScriptTarget.ESNext,
        },
      }).outputText,
    };
  },
});
const [{ QuestionAnswerPanel }, { QuestionSummaryCard, PlanConfirmationCard }] = await Promise.all([
  import("../../../apps/web/src/features/assistant/QuestionAnswerPanel.tsx"),
  import("../../../apps/web/src/features/assistant/QuestionSummaryCard.tsx"),
]);
hooks.deregister();
afterEach(() => setActiveLocale("zh-CN"));

const decision: DecisionRecord = {
  requestId: "request-1",
  taskId: "task-1",
  conversationId: "conversation-1",
  turnId: "turn-1",
  messageId: "message-1",
  stage: "planning",
  planRevision: 1,
  status: "waiting_input",
  questions: [
    {
      id: "duration",
      question: "Duration?",
      options: [
        { id: "8s", label: "8s", impact: "Standard pace" },
        { id: "5s", label: "5s", impact: "Faster pace" },
      ],
    },
  ],
};

const multiDecision = {
  ...decision,
  questions: [{ ...decision.questions[0], multiSelect: true }],
};

function panel(
  draft: QuestionGroupDraft = {},
  props: Partial<ComponentProps<typeof QuestionAnswerPanel>> = {},
) {
  return renderToStaticMarkup(
    createElement(QuestionAnswerPanel, {
      decision,
      draft,
      activeIndex: 0,
      onChangeIndex: () => {},
      onUpdateDraft: () => draft,
      onSubmit: () => {},
      onDefer: () => {},
      ...props,
    }),
  );
}

for (const [locale, recommended, customAria] of [
  ["zh-CN", "（推荐）", "输入自定义回答"],
  ["en-US", " (Recommended)", "Type a custom answer"],
] as const) {
  test(`first option is recommended but not answered by default in ${locale}`, () => {
    setActiveLocale(locale);
    const html = panel();
    assert.ok(html.includes(`8s${recommended}`));
    assert.equal(html.split(recommended).length - 1, 1);
    assert.equal((html.match(/aria-checked="false"/g) ?? []).length, 2);
    assert.ok(!html.includes('aria-checked="true"'));
    assert.ok(html.includes(`aria-label="${customAria}"`));
    assert.ok(!html.includes("data-question-submit-button"));
    if (locale === "en-US") assert.doesNotMatch(html, /[\u3400-\u9fff]/);

    const summary = renderToStaticMarkup(
      createElement(QuestionSummaryCard, {
        decision: { ...decision, status: "invalidated" },
      }),
    );
    assert.ok(summary.includes(`8s${recommended} · 5s`));
    const preview = renderToStaticMarkup(createElement(QuestionSummaryCard, { decision, busy: true }));
    assert.ok(preview.includes("Duration?"));
    assert.ok(preview.includes(`8s${recommended} · 5s`));
    assert.doesNotMatch(preview, /<button|<input|<textarea/);
  });
}

test("radio and checkbox rendering reflect the actual per-question selection", () => {
  let selected = applyOptionSelection(undefined, "8s");
  let html = panel({ duration: selected });
  assert.equal((html.match(/role="radio"/g) ?? []).length, 2);
  assert.match(html, /aria-checked="true" data-question-option="8s"/);
  selected = applyOptionSelection(selected, "5s", true);
  html = panel({ duration: selected }, { decision: multiDecision });
  assert.equal((html.match(/role="checkbox"/g) ?? []).length, 2);
  assert.equal((html.match(/aria-checked="true"/g) ?? []).length, 2);
  assert.ok(html.includes("data-question-submit-button"));
});

test("an empty question list renders no panel", () => {
  assert.equal(panel({}, { decision: { ...decision, questions: [] } }), "");
});

test("optional badges in the panel and summary require a usable default", () => {
  for (const defaults of [{}, { defaultOptionIds: ["8s"] }, { defaultText: "Match the music" }]) {
    const question = { ...decision.questions[0], required: false, ...defaults };
    const record = { ...decision, questions: [question] };
    const html = panel({}, { decision: record });
    const summary = renderToStaticMarkup(createElement(QuestionSummaryCard, {
      decision: { ...record, status: "answer_saved" },
    }));
    const skippable = Object.keys(defaults).length > 0;
    assert.equal(html.includes("data-question-default-button"), skippable);
    assert.equal(html.includes("cw-question-optional-badge"), skippable);
    assert.equal(summary.includes("cw-question-optional-badge"), skippable);
    assert.equal(Boolean(buildSubmissionAnswers([question], {})), skippable);
  }
});

test("untouched optional questions show the defaults that will be submitted without Skip", () => {
  const questions = [
    { ...decision.questions[0], required: false, defaultOptionIds: ["5s"] },
    { ...decision.questions[0], id: "timing", required: false, defaultText: "Match the soundtrack" },
  ];
  const at = (activeIndex: number) => panel({}, { decision: { ...decision, questions }, activeIndex });
  const first = at(0);
  assert.match(first, /aria-checked="true" data-question-option="5s"[^>]*is-highlighted/);
  assert.match(first, /aria-checked="false" data-question-option="8s"/);
  const second = at(1);
  assert.match(second, /Match the soundtrack/);
  assert.doesNotMatch(second, /is-highlighted|aria-checked="true"/);
  assert.deepEqual(buildSubmissionAnswers(questions, {}), [
    { questionId: "duration", source: "default", selectedOptionIds: [], customText: null },
    { questionId: "timing", source: "default", selectedOptionIds: [], customText: null },
  ]);
  const cleared = { timing: applyCustomAnswerText(undefined, "") };
  assert.doesNotMatch(panel(cleared, { decision: { ...decision, questions }, activeIndex: 1 }), /Match the soundtrack/);
  assert.equal(buildSubmissionAnswers(questions, cleared), null);
});

test("a skipped question checks the declared option even when it is not recommended", () => {
  const question = { ...decision.questions[0], required: false, defaultOptionIds: ["5s"] };
  const draft = { duration: applyQuestionDefault(question) };
  const html = panel(draft, { decision: { ...decision, questions: [question] } });
  assert.match(html, /aria-checked="true" data-question-option="5s"[^>]*is-highlighted/);
  assert.match(html, /aria-checked="false" data-question-option="8s"/);
  assert.deepEqual(buildSubmissionAnswers([question], draft), [
    { questionId: "duration", source: "default", selectedOptionIds: [], customText: null },
  ]);
});

test("a restored default follows the question and shows its text in either editor", () => {
  setActiveLocale("en-US");
  const question = { ...decision.questions[0], required: false, defaultText: "Match the soundtrack" };
  const draft = { duration: applyQuestionDefault({ ...question, defaultText: "Old value" }) };
  for (const onEditCustomInComposer of [undefined, () => {}]) {
    const html = panel(draft, { decision: { ...decision, questions: [question] }, onEditCustomInComposer });
    assert.match(html, /Default/);
    assert.match(html, /Match the soundtrack/);
    assert.doesNotMatch(html, /Old value|is-highlighted|aria-checked="true"/);
  }
});

test("custom input clears selected options and supports either inline or host-composer editing", () => {
  const draft = {
    duration: applyCustomAnswerText(
      applyOptionSelection(undefined, "8s"),
      "12 seconds, keep the ending",
    ),
  };
  const inline = panel(draft);
  assert.ok(!inline.includes('aria-checked="true"'));
  assert.match(
    inline,
    /<textarea[^>]*>12 seconds, keep the ending<\/textarea>/,
  );
  assert.ok(inline.includes("data-question-submit-button"));
  const hosted = panel(draft, { onEditCustomInComposer: () => {} });
  assert.ok(!hosted.includes("<textarea"));
  assert.ok(hosted.includes('data-active-answer-source="custom"'));
});

test("four-question navigation restores each draft and only optional defaults expose skipping", () => {
  const questions = Array.from({ length: 4 }, (_, index) => ({
    ...decision.questions[0],
    id: `q${index}`,
  }));
  questions[3] = { ...questions[3], required: false, defaultOptionIds: ["8s"] };
  const draft = {
    q0: applyCustomAnswerText(undefined, "12 seconds"),
    q1: applyOptionSelection(undefined, "5s"),
  };
  const at = (activeIndex: number) => panel(draft, { decision: { ...decision, questions }, activeIndex });
  const first = at(0);
  assert.ok(first.includes("12 seconds"));
  assert.match(first, /data-question-prev-button="true"[^>]*disabled=""/);
  assert.ok(!first.includes("data-question-default-button"));
  assert.match(at(1), /aria-checked="true" data-question-option="5s"/);
  const last = at(3);
  assert.ok(last.includes("data-question-default-button"));
  assert.match(last, /data-question-next-button="true"[^>]*disabled=""/);
  assert.ok(at(0).includes("12 seconds"));
});

test("disabled and submitting panels disable options, custom input and navigation", () => {
  const questions = [decision.questions[0], { ...decision.questions[0], id: "q2" }];
  for (const props of [{ disabled: true }, { submitting: true }]) {
    const html = panel({}, { ...props, decision: { ...decision, questions } });
    for (const tag of html.matchAll(/<(button|textarea)\b[^>]*>/g)) {
      assert.ok(tag[0].includes('disabled=""'), tag[0]);
    }
  }
});

test("summary shows saved answer sources and limits continuation actions to retryable states", () => {
  setActiveLocale("en-US");
  const answered: DecisionRecord = {
    ...decision,
    status: "answer_saved",
    continuationId: "continuation-1",
    answers: [
      {
        questionId: "duration",
        source: "custom",
        selectedOptionIds: [],
        customText: "12 seconds",
      },
    ],
  };
  const render = (value: DecisionRecord, extra = {}) =>
    renderToStaticMarkup(
      createElement(QuestionSummaryCard, {
        decision: value,
        onContinue: () => {},
        onToggleExpand: () => {},
        ...extra,
      }),
    );
  assert.ok(render(decision).includes("is-reopenable"));
  assert.match(render(decision, { busy: true }), /is-reopenable[^>]*disabled/);
  assert.ok(!render(decision, { expanded: true }).includes("is-reopenable"));
  const saved = render(answered);
  assert.ok(saved.includes("Custom answer"));
  assert.ok(saved.includes("12 seconds"));
  assert.ok(saved.includes("cw-question-continue-button"));
  assert.ok(!saved.includes("Recommended"));
  assert.match(
    render(answered, { busy: true }),
    /cw-question-continue-button" disabled=""/,
  );
  const failure = render({
    ...answered,
    status: "resume_failed",
    errorCode: "continuation_plan_missing",
  });
  assert.ok(failure.includes("Retry continuation"));
  assert.ok(failure.includes("The revised plan did not arrive"));
  for (const status of [
    "completed",
    "invalidated",
    "status_unknown",
    "resuming",
  ] as const) {
    assert.ok(
      !render({ ...answered, status }).includes("cw-question-continue-button"),
    );
  }
  assert.ok(
    render({
      ...answered,
      answers: [
        {
          questionId: "duration",
          source: "default",
          selectedOptionIds: ["8s"],
        },
      ],
    }).includes("Default"),
  );
  assert.ok(render(answered, { conflictNotice: true }).includes("another tab"));
});

test("invalid restored options neither check radios nor enable multi-select submission", () => {
  const item = applyOptionSelection(undefined, "8s");
  const single = panel({ duration: { ...item, selectedOptionIds: ["8s", "5s"] } });
  assert.doesNotMatch(single, /aria-checked="true"/);
  const stale = panel({ duration: applyOptionSelection(undefined, "obsolete") }, {
    decision: multiDecision,
  });
  assert.match(stale, /data-question-submit-button[^>]*disabled/);
});

const planTask = {
  taskId: "task", conversationId: "chat", mode: "ask", runtime: "default",
  segmentTurnIds: ["turn"], stage: "waiting_confirmation", planRevision: 2,
  plan: { summary: "Storyboard", revision: 2, updatedAtTurnId: "turn", steps: [] },
} satisfies DecisionTask;

test("only the current executable revision offers confirmation", () => {
  const render = (overrides: Partial<DecisionTask>) => renderToStaticMarkup(
    createElement(PlanConfirmationCard, { task: { ...planTask, ...overrides }, onConfirm: () => {} }),
  );
  for (const [locale, waiting, review, verify] of [
    ["zh-CN", "待确认执行", "仅供审阅", "执行状态待核对"],
    ["en-US", "Waiting for confirmation", "For review only", "Execution status needs verification"],
  ] as const) {
    setActiveLocale(locale);
    const executable = render({ pendingWrites: [] });
    const planOnly = render({ planOnly: true });
    const unresolved = render({ pendingWrites: [{ callId: "cli:previous" }] });
    assert.ok(executable.includes(waiting));
    assert.match(executable, /data-confirm-plan-button/);
    assert.ok(planOnly.includes(review));
    assert.doesNotMatch(planOnly, /data-confirm-plan-button/);
    assert.doesNotMatch(unresolved, /data-confirm-plan-button/);
    assert.ok(unresolved.includes(verify));
  }
  assert.doesNotMatch(render({ mode: "auto" }), /data-confirm-plan-button/);
  assert.doesNotMatch(render({ planRevision: 3 }), /data-confirm-plan-button/);
});

test("plan previews expose every step status as localized text without action controls", () => {
  const statuses = ["pending", "in_progress", "completed", "failed"] as const;
  const steps = statuses.map(status => ({ id: status, content: "Scene", status }));
  const task = { ...planTask, plan: { ...planTask.plan, steps } };
  for (const [locale, labels] of [
    ["zh-CN", ["待执行", "执行中", "已完成", "失败"]],
    ["en-US", ["Pending", "In progress", "Completed", "Failed"]],
  ] as const) {
    setActiveLocale(locale);
    const html = renderToStaticMarkup(createElement(PlanConfirmationCard, { task }));
    assert.deepEqual([...html.matchAll(/class="cw-plan-step-status">([^<]+)</g)].map((match) => match[1]), labels);
    assert.doesNotMatch(html, /<button|<select|<textarea/);
  }
});
