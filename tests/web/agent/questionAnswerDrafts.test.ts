import assert from "node:assert/strict";
import { test } from "node:test";
import { RULE_FACTS } from "../../../apps/web/src/contracts/ruleFacts.generated.ts";
import type { DecisionQuestion } from "../../../apps/web/src/features/assistant/decisionTypes.ts";
import {
  applyComposerAnswerInput,
  applyCustomAnswerText,
  applyOptionSelection,
  applyQuestionDefault,
  buildSubmissionAnswers,
  canUseQuestionDefault,
  clearQuestionDraft,
  effectiveQuestionDraftItem,
  formatAnsweredValue,
  formatContinuationError,
  formatOrderedOptionsSummary,
  readQuestionDraft,
  resolveNextAnswerAction,
  shouldShowQuestionSubmit,
  writeQuestionDraft,
} from "../../../apps/web/src/features/assistant/questionAnswerDrafts.ts";
import { setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";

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
  assert.deepEqual(applyOptionSelection(single, "5s").selectedOptionIds, ["5s"]);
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

test("editing a skipped multi-select toggles the visible defaults and submits explicit options", () => {
  const question = { ...sampleQuestion, multiSelect: true, required: false, defaultOptionIds: ["5s", "15s"] };
  const edited = applyOptionSelection(applyQuestionDefault(question), "5s", true);
  assert.deepEqual(buildSubmissionAnswers([question], { duration: edited }), [
    { questionId: "duration", source: "options", selectedOptionIds: ["15s"], customText: null },
  ]);
});

test("clearing an answer requires another choice or an explicit skip before submission", () => {
  const options = { ...sampleQuestion, multiSelect: true, required: false, defaultOptionIds: ["5s"] };
  const text = { ...sampleQuestion, required: false, defaultText: "Match the soundtrack" };
  const replacement = applyCustomAnswerText(applyQuestionDefault(text), "12 seconds");
  for (const [question, cleared] of [
    [options, applyOptionSelection(applyQuestionDefault(options), "5s", true)],
    [text, applyCustomAnswerText(replacement, "")],
    [text, applyComposerAnswerInput(replacement, "  ")],
  ] as const) {
    const draft = { duration: cleared };
    assert.equal(buildSubmissionAnswers([question], draft), null);
    assert.deepEqual(resolveNextAnswerAction([question], draft, 0), { nextIndex: 0 });
    const skipped = { duration: applyQuestionDefault(question) };
    assert.equal(buildSubmissionAnswers([question], skipped)?.[0].source, "default");
  }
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
      customText: null,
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
  const ids = ["restore", "conversation-1", "request-1"] as const;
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
  storage.set(key, JSON.stringify({
    ...draft,
    duration: { source: "custom", customText: null },
    invalidOptions: { ...draft.second, selectedOptionIds: ["8s", 3] },
    invalidSource: { ...draft.first, source: "other" },
    invalidComposer: { ...draft.first, composerText: 3 },
  }));
  const restored = readQuestionDraft(...ids);
  assert.equal(buildSubmissionAnswers([sampleQuestion], restored), null);
  assert.deepEqual(restored, draft);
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

test("continuation errors use the current locale for known and unknown codes", () => {
  const errors = {
    "en-US": {
      fallback: "Could not continue. Try again.",
      resume: "Could not start the continuation. Check the Agent configuration and try again.",
      plan: "The answer is saved. The revised plan did not arrive. Continue to update the plan.",
      unknownStatus: "The previous execution status needs verification and was not resent automatically.",
    },
    "zh-CN": {
      fallback: "未能继续，请重试。",
      resume: "未能启动接续。请检查助手配置后重试。",
      plan: "答案已保存，修订计划尚未生成。可继续更新计划。",
      unknownStatus: "上一轮请求执行状态待核对，未自动重复发送。",
    },
  } as const;
  for (const locale of ["en-US", "zh-CN"] as const) {
    setActiveLocale(locale);
    const copy = errors[locale];
    for (const error of ["Service unavailable", "助手运行时不可用。"]) {
      assert.equal(formatContinuationError({ error }), copy.fallback);
      assert.equal(formatContinuationError({ error, errorCode: "future_error" }), copy.fallback);
      assert.equal(formatContinuationError({ error, errorCode: "continuation_resume_failed" }), copy.resume);
      assert.equal(formatContinuationError({ error, errorCode: "continuation_plan_missing" }), copy.plan);
      assert.equal(formatContinuationError({ error, errorCode: "continuation_status_unknown" }), copy.unknownStatus);
    }
  }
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
      [{ ...answer, questionId: "elements", customText: expected }],
    );
  }
});

test("multi-select, optional defaults and draft isolation by project, conversation and request ID", () => {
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
  assert.deepEqual(buildSubmissionAnswers([optional], { duration: pacing }), [
    { questionId: "duration", source: "default", selectedOptionIds: [], customText: null },
  ]);

  const original = ["proj-a", "conversation-1", "req-1"] as const;
  const neighbors = [
    ["proj-b", "conversation-1", "req-1"],
    ["proj-a", "conversation-2", "req-1"],
    ["proj-a", "conversation-1", "req-2"],
  ] as const;
  writeQuestionDraft(...original, { elements, pacing });
  for (const [project, conversation, request] of neighbors) {
    const text = [project, conversation, request].join("/");
    writeQuestionDraft(project, conversation, request, {
      elements: applyCustomAnswerText(undefined, text),
    });
  }
  assert.deepEqual(readQuestionDraft(...original), { elements, pacing });
  clearQuestionDraft(...original);
  assert.deepEqual(readQuestionDraft(...original), {});
  for (const [project, conversation, request] of neighbors) {
    assert.equal(
      readQuestionDraft(project, conversation, request).elements.customText,
      [project, conversation, request].join("/"),
    );
    clearQuestionDraft(project, conversation, request);
  }
});

test("submit button stays reachable on the last single-select question of a multi-question group", () => {
  const group = [sampleQuestion, {
    ...sampleQuestion,
    id: "aspect",
    question: "请选择画幅比例",
    options: [
      { id: "16:9", label: "16:9", impact: "横屏" },
      { id: "9:16", label: "9:16", impact: "竖屏" },
    ],
  }];
  const preset = { duration: applyOptionSelection(undefined, "8s") };
  const custom = { duration: applyCustomAnswerText(undefined, "10 秒") };
  assert.equal(shouldShowQuestionSubmit([sampleQuestion], preset, 0), false);
  assert.equal(shouldShowQuestionSubmit([sampleQuestion], custom, 0), true);

  const onlySecond = { aspect: applyOptionSelection(undefined, "16:9") };
  assert.equal(shouldShowQuestionSubmit(group, onlySecond, 1), false);
  const both = { ...preset, ...onlySecond };
  assert.equal(shouldShowQuestionSubmit(group, both, 0), true);
  assert.equal(shouldShowQuestionSubmit(group, both, 1), true);
});

test("restored options must belong to the current question and respect selection cardinality", () => {
  const answer = applyOptionSelection(undefined, "8s");
  const multi = { ...sampleQuestion, multiSelect: true };
  for (const selectedOptionIds of [["8s", "5s"], ["8s", "8s"], ["obsolete"]]) {
    const draft = { duration: { ...answer, selectedOptionIds } };
    assert.equal(buildSubmissionAnswers([sampleQuestion], draft), null);
  }
  const stale = { duration: { ...answer, selectedOptionIds: ["8s", "obsolete"] } };
  assert.equal(buildSubmissionAnswers([multi], stale), null);
  const corrected = applyOptionSelection(effectiveQuestionDraftItem(multi, stale.duration), "5s", true);
  assert.deepEqual(buildSubmissionAnswers([multi], { duration: corrected })?.[0].selectedOptionIds, ["5s"]);
  const duplicate = { duration: { ...answer, selectedOptionIds: ["5s", "8s", "5s"] } };
  assert.deepEqual(buildSubmissionAnswers([multi], duplicate)?.[0].selectedOptionIds, ["5s", "8s"]);
});

test("custom submissions count Unicode code points and preserve overlong drafts", () => {
  const text = "🌊".repeat(RULE_FACTS.promptMaxLength);
  for (const apply of [applyCustomAnswerText, applyComposerAnswerInput]) {
    const exact = apply(undefined, text);
    assert.equal(buildSubmissionAnswers([sampleQuestion], { duration: exact })?.[0].customText, text);
    const long = apply(undefined, text + "字");
    assert.ok(buildSubmissionAnswers([sampleQuestion], { duration: long }) === null);
    assert.equal(long.customText, text + "字");
  }
});
