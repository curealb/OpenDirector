import assert from "node:assert/strict";
import { test } from "node:test";
import type { DecisionQuestion } from "../src/canvas/decisionTypes.ts";
import {
  applyComposerAnswerInput,
  applyCustomAnswerText,
  applyOptionSelection,
  applyQuestionDefault,
  buildSubmissionAnswers,
  canUseQuestionDefault,
  clearQuestionDraft,
  formatAnsweredValue,
  formatContinuationError,
  formatOrderedOptionsSummary,
  readQuestionDraft,
  resolveNextAnswerAction,
  shouldShowQuestionSubmit,
  writeQuestionDraft,
} from "../src/canvas/questionAnswerDrafts.ts";
import { setActiveLocale } from "../src/i18n/messages.ts";

const sampleQuestion: DecisionQuestion = {
  id: "duration",
  question: "视频成片的目标时长是多少？",
  multiSelect: false,
  required: true,
  options: [
    { id: "8s", label: "8 秒", impact: "标准节奏" },
    { id: "5s", label: "5 秒", impact: "快节奏" },
    { id: "15s", label: "15 秒", impact: "舒缓叙事" },
  ],
};

test("summary card formats ordered options and appends recommended badge only to the first item in both locales", () => {
  setActiveLocale("zh-CN");
  assert.equal(
    formatOrderedOptionsSummary(sampleQuestion),
    "8 秒（推荐） · 5 秒 · 15 秒",
  );

  const enQuestion = {
    ...sampleQuestion,
    options: sampleQuestion.options.map((option) => ({
      ...option,
      label: option.id,
    })),
  };
  setActiveLocale("en-US");
  assert.equal(
    formatOrderedOptionsSummary(enQuestion),
    "8s (Recommended) · 5s · 15s",
  );
  setActiveLocale("zh-CN");
});

test("single selection replaces the prior option; multi selection toggles without mutating earlier drafts", () => {
  const single = applyOptionSelection(undefined, "8s");
  assert.deepEqual(applyOptionSelection(single, "5s").selectedOptionIds, [
    "5s",
  ]);
  assert.deepEqual(single.selectedOptionIds, ["8s"]);
  const both = applyOptionSelection(single, "5s", true);
  assert.deepEqual(both.selectedOptionIds, ["8s", "5s"]);
  const last = applyOptionSelection(both, "8s", true);
  assert.deepEqual(last.selectedOptionIds, ["5s"]);
  assert.equal(applyOptionSelection(last, "5s", true).source, null);
  assert.deepEqual(both.selectedOptionIds, ["8s", "5s"]);
  const custom = applyComposerAnswerInput(both, "Exact custom answer");
  assert.deepEqual(applyOptionSelection(custom, "15s", true), {
    source: "options",
    selectedOptionIds: ["15s"],
    customText: "",
    composerText: "",
  });
  assert.equal(
    buildSubmissionAnswers([sampleQuestion], {
      duration: applyCustomAnswerText(single, "   "),
    }),
    null,
  );
});

test("skipping uses only declared optional defaults and navigation returns to unanswered questions", () => {
  const optional = {
    ...sampleQuestion,
    id: "optional",
    required: false,
    defaultText: "Use project length",
  };
  const required = { ...sampleQuestion, id: "required" };
  assert.equal(buildSubmissionAnswers([sampleQuestion], {}), null);
  assert.deepEqual(buildSubmissionAnswers([optional], {}), [
    {
      questionId: "optional",
      source: "default",
      selectedOptionIds: [],
      customText: "Use project length",
    },
  ]);
  assert.equal(
    canUseQuestionDefault({ ...required, defaultText: "Cannot skip" }),
    false,
  );
  assert.deepEqual(resolveNextAnswerAction([required, optional], {}, 0), {
    nextIndex: 1,
  });
  assert.deepEqual(resolveNextAnswerAction([required, optional], {}, 1), {
    nextIndex: 0,
  });
  const draft = { required: applyOptionSelection(undefined, "8s") };
  assert.deepEqual(resolveNextAnswerAction([required, optional], draft, 1), {
    answers: buildSubmissionAnswers([required, optional], draft),
  });
});

test("per-question drafts restore from session storage and survive unavailable storage", (t) => {
  const originalStorage = Object.getOwnPropertyDescriptor(
    globalThis,
    "sessionStorage",
  );
  const storage = new Map<string, string>();
  Object.defineProperty(globalThis, "sessionStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => storage.set(key, value),
      removeItem: (key: string) => storage.delete(key),
    },
  });
  t.after(() => {
    if (originalStorage)
      Object.defineProperty(globalThis, "sessionStorage", originalStorage);
    else Reflect.deleteProperty(globalThis, "sessionStorage");
  });
  const ids = ["restore", "task-1", "request-1"] as const;
  const draft = {
    first: applyCustomAnswerText(undefined, "Keep this exact wording"),
    second: applyOptionSelection(undefined, "8s"),
  };
  writeQuestionDraft(...ids, draft);
  const [key, serialized] = [...storage.entries()][0];
  assert.deepEqual(JSON.parse(serialized), draft);
  clearQuestionDraft(...ids);
  assert.equal(storage.size, 0);
  storage.set(key, serialized);
  assert.deepEqual(readQuestionDraft(...ids), draft);
  clearQuestionDraft(...ids);
  storage.set(key, "{broken json");
  assert.deepEqual(readQuestionDraft(...ids), {});
  Object.defineProperty(globalThis, "sessionStorage", {
    configurable: true,
    get: () => {
      throw new Error("Storage unavailable");
    },
  });
  writeQuestionDraft(...ids, draft);
  assert.deepEqual(readQuestionDraft(...ids), draft);
  clearQuestionDraft(...ids);
  assert.deepEqual(readQuestionDraft(...ids), {});
});

test("continuation errors use stable codes and localize legacy Chinese details in English", () => {
  const legacy = { error: "助手运行时不可用。" };
  const coded = { ...legacy, errorCode: "continuation_resume_failed" };
  setActiveLocale("en-US");
  const retry =
    "Could not start the continuation. Check the Agent configuration and try again.";
  assert.equal(formatContinuationError(coded), retry);
  assert.equal(formatContinuationError(legacy), retry);
  assert.equal(
    formatContinuationError({ error: "Service unavailable" }),
    "Service unavailable",
  );
  assert.equal(
    formatContinuationError({ errorCode: "continuation_plan_missing" }),
    "The answer is saved. The revised plan did not arrive. Continue to update the plan.",
  );
  setActiveLocale("zh-CN");
  assert.equal(
    formatContinuationError(coded),
    "未能启动接续。请检查助手配置后重试。",
  );
  assert.equal(formatContinuationError(legacy), legacy.error);
});

test("custom answer switches source explicitly and never merges with preset options", () => {
  const selected = applyOptionSelection(undefined, "8s", false);
  assert.deepEqual(selected, {
    source: "options",
    selectedOptionIds: ["8s"],
    customText: "",
    composerText: "",
  });

  const customText = "12 秒，最后留 3 秒空镜";
  const custom = applyCustomAnswerText(selected, customText);
  assert.deepEqual(custom, {
    source: "custom",
    selectedOptionIds: [],
    customText,
    composerText: "",
  });
  const answer = {
    questionId: "duration",
    source: "custom" as const,
    selectedOptionIds: [],
    customText,
  };
  assert.deepEqual(
    buildSubmissionAnswers([sampleQuestion], { duration: custom }),
    [answer],
  );
  assert.equal(formatAnsweredValue(sampleQuestion, answer).text, customText);

  const multiQuestion = {
    ...sampleQuestion,
    id: "elements",
    multiSelect: true,
  };
  const multiSelected = applyOptionSelection(undefined, "8s", true);
  const typed = applyComposerAnswerInput(multiSelected, "  自定义元素 C  ");
  const stale = { ...multiSelected, composerText: "自定义元素 D" };
  for (const [draft, expected] of [
    [typed, "自定义元素 C"],
    [stale, "自定义元素 D"],
  ] as const) {
    assert.deepEqual(
      buildSubmissionAnswers([multiQuestion], { elements: draft }),
      [
        {
          questionId: "elements",
          source: "custom",
          selectedOptionIds: [],
          customText: expected,
        },
      ],
    );
  }
});

test("multi-select, optional defaults and draft isolation by project, task and request ID", () => {
  const optional = {
    ...sampleQuestion,
    required: false,
    defaultOptionIds: ["8s"],
  };
  assert.equal(canUseQuestionDefault(sampleQuestion), false);
  assert.equal(
    canUseQuestionDefault({ ...sampleQuestion, required: false }),
    false,
  );
  assert.equal(canUseQuestionDefault(optional), true);

  const first = applyOptionSelection(undefined, "empty_shot", true);
  const elements = applyOptionSelection(first, "close_up", true);
  assert.deepEqual(elements.selectedOptionIds, ["empty_shot", "close_up"]);
  const pacing = applyQuestionDefault(optional);
  assert.equal(pacing.source, "default");
  assert.deepEqual(pacing.selectedOptionIds, ["8s"]);

  const original = ["proj-a", "task-1", "req-1"] as const;
  const neighbors = [
    ["proj-b", "task-1", "req-1"],
    ["proj-a", "task-2", "req-1"],
    ["proj-a", "task-1", "req-2"],
  ] as const;
  writeQuestionDraft(...original, { elements, pacing });
  for (const [project, task, request] of neighbors) {
    const text = [project, task, request].join("/");
    writeQuestionDraft(project, task, request, {
      elements: applyCustomAnswerText(undefined, text),
    });
  }
  assert.deepEqual(readQuestionDraft(...original), { elements, pacing });
  clearQuestionDraft(...original);
  assert.deepEqual(readQuestionDraft(...original), {});
  for (const [project, task, request] of neighbors) {
    assert.equal(
      readQuestionDraft(project, task, request).elements.customText,
      [project, task, request].join("/"),
    );
    clearQuestionDraft(project, task, request);
  }
});

test("submit button stays reachable on the last single-select question of a multi-question group", () => {
  const secondQuestion: DecisionQuestion = {
    ...sampleQuestion,
    id: "aspect",
    question: "请选择画幅比例",
    options: [
      { id: "16:9", label: "16:9", impact: "横屏" },
      { id: "9:16", label: "9:16", impact: "竖屏" },
    ],
  };

  // Single-question preset stays click-to-submit without showing a separate submit footer,
  // while custom answers expose the submit button.
  const singlePreset = {
    duration: applyOptionSelection(undefined, "8s", false),
  };
  assert.equal(
    shouldShowQuestionSubmit([sampleQuestion], singlePreset, 0),
    false,
  );
  const singleCustom = { duration: applyCustomAnswerText(undefined, "10 秒") };
  assert.equal(
    shouldShowQuestionSubmit([sampleQuestion], singleCustom, 0),
    true,
  );

  // Multi-question out-of-order completion: Q2 answered first via preset, then Q1 answered,
  // advancing back to Q2 (index 1). Submit button must remain visible on Q2.
  const onlySecond = { aspect: applyOptionSelection(undefined, "16:9", false) };
  assert.equal(
    shouldShowQuestionSubmit([sampleQuestion, secondQuestion], onlySecond, 1),
    false,
  );
  const bothAnswered = {
    ...onlySecond,
    duration: applyOptionSelection(undefined, "8s", false),
  };
  assert.equal(
    shouldShowQuestionSubmit([sampleQuestion, secondQuestion], bothAnswered, 0),
    true,
  );
  assert.equal(
    shouldShowQuestionSubmit([sampleQuestion, secondQuestion], bothAnswered, 1),
    true,
  );
});
