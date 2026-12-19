import { createElement, useState } from "react";
import type { CanvasNode } from "../../apps/web/src/features/providers/model";
import { createRoot } from "react-dom/client";
import type { ChatMessage } from "../../apps/web/src/backend/chat";
import { CanvasIcon } from "../../apps/web/src/features/canvas/CanvasIcon";
import { QuestionAnswerPanel } from "../../apps/web/src/features/assistant/QuestionAnswerPanel";
import { clearQuestionDraft, readQuestionDraft, writeQuestionDraft } from "../../apps/web/src/features/assistant/questionAnswerDrafts";
import { AssistantReply } from "../../apps/web/src/features/assistant/AssistantReply";
import { setActiveLocale, translate } from "../../apps/web/src/i18n/messages";
import type { Translate } from "../../apps/web/src/i18n/I18nProvider";
import type { Locale } from "../../apps/web/src/i18n/types";
import "../../apps/web/src/features/assistant/assistant-experience.css";
import "../../apps/web/src/features/assistant/assistant-panel.css";

export function mountReply(element: HTMLElement) {
  setActiveLocale("en-US");
  const root = createRoot(element);
  return {
    render(message: ChatMessage, thinking = false, locale: Locale = "en-US", interactive = false) {
      setActiveLocale(locale);
      const t = ((key, params) => translate(locale, key, params)) as Translate;
      root.render(createElement(AssistantReply, { message, thinking, t, onSuggestion: interactive ? () => {} : undefined }));
    },
    renderPlacement(message: ChatMessage, projectId: string, visibleNodes: CanvasNode[]) {
      const canvas = { projectId, visibleNodes, locate: (id: string) => { element.dataset.located = id; } };
      root.render(createElement(AssistantReply, { message, thinking: false, canvas }));
    },
    unmount() { root.unmount(); },
  };
}

const draftKey = ["activity", "chat", "request"] as const;

function QuestionFixture() {
  const [index, setIndex] = useState(0);
  const [draft, setDraft] = useState(() => readQuestionDraft(...draftKey));
  const [submitted, setSubmitted] = useState<string[]>();
  if (submitted) return <output data-question-submitted>{submitted.join(",")}</output>;
  return (
    <QuestionAnswerPanel
      decision={{
        requestId: "request", taskId: "task", conversationId: "chat", turnId: "turn",
        messageId: "message", stage: "planning", planRevision: 1, status: "waiting_input",
        questions: ["pace", "duration", "shots", "color"].map((id) => ({
          id, question: id, multiSelect: id === "shots",
          required: id === "color",
          defaultOptionIds: id === "pace" ? ["pace8"] : id === "shots" ? ["shots2"] : [],
          defaultText: id === "duration" ? "Match the soundtrack" : null,
          options: (id === "pace" ? [1, 2, 3, 4, 5, 6, 7, 8] : [1, 2, 3]).map((n) => ({
            id: id + n, label: String(n), impact: id,
          })),
        })),
      }}
      activeIndex={index}
      onChangeIndex={setIndex}
      draft={draft}
      onUpdateDraft={(id, update) => {
        const next = { ...draft, [id]: update(draft[id]) };
        writeQuestionDraft(...draftKey, next);
        setDraft(next);
        return next;
      }}
      onSubmit={(_, answers) => {
        clearQuestionDraft(...draftKey);
        setSubmitted(answers.map((answer) => answer.source));
      }}
      onDefer={() => {}}
    />
  );
}

export function mountQuestions(element: HTMLElement) {
  createRoot(element).render(
    <>
      <QuestionFixture />
      <div hidden>
        <CanvasIcon name="check" data-reference-icon="check" />
        <CanvasIcon name="arrowRight" data-reference-icon="arrowRight" />
      </div>
    </>,
  );
}
