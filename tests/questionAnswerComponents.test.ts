import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import test, { afterEach } from "node:test";
import { createElement, type ComponentProps } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import type { DecisionRecord } from "../src/canvas/decisionTypes.ts";
import {
  applyCustomAnswerText,
  applyOptionSelection,
  type QuestionGroupDraft,
} from "../src/canvas/questionAnswerDrafts.ts";
import { setActiveLocale } from "../src/i18n/messages.ts";

// Node strips plain TypeScript; compile the real TSX components for rendering.
const hooks = registerHooks({
  load(url, context, nextLoad) {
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
const [{ QuestionAnswerPanel }, { QuestionSummaryCard }] = await Promise.all([
  import("../src/canvas/QuestionAnswerPanel.tsx"),
  import("../src/canvas/QuestionSummaryCard.tsx"),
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
  });
}

test("radio and checkbox rendering reflect the actual per-question selection", () => {
  let selected = applyOptionSelection(undefined, "8s");
  let html = panel({ duration: selected });
  assert.equal((html.match(/role="radio"/g) ?? []).length, 2);
  assert.match(html, /aria-checked="true" data-question-option="8s"/);
  selected = applyOptionSelection(selected, "5s", true);
  html = panel(
    { duration: selected },
    {
      decision: {
        ...decision,
        questions: [{ ...decision.questions[0], multiSelect: true }],
      },
    },
  );
  assert.equal((html.match(/role="checkbox"/g) ?? []).length, 2);
  assert.equal((html.match(/aria-checked="true"/g) ?? []).length, 2);
  assert.ok(html.includes("data-question-submit-button"));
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
  const first = panel(draft, { decision: { ...decision, questions } });
  assert.ok(first.includes("12 seconds"));
  assert.match(first, /data-question-prev-button="true"[^>]*disabled=""/);
  assert.ok(!first.includes("data-question-default-button"));
  const second = panel(draft, {
    decision: { ...decision, questions },
    activeIndex: 1,
  });
  assert.match(second, /aria-checked="true" data-question-option="5s"/);
  const last = panel(draft, {
    decision: { ...decision, questions },
    activeIndex: 3,
  });
  assert.ok(last.includes("data-question-default-button"));
  assert.match(last, /data-question-next-button="true"[^>]*disabled=""/);
  assert.ok(
    panel(draft, {
      decision: { ...decision, questions },
      activeIndex: 0,
    }).includes("12 seconds"),
  );
});

test("disabled and submitting panels disable options, custom input and navigation", () => {
  for (const props of [{ disabled: true }, { submitting: true }]) {
    const html = panel(
      {},
      {
        ...props,
        decision: {
          ...decision,
          questions: [
            decision.questions[0],
            { ...decision.questions[0], id: "q2" },
          ],
        },
      },
    );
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
