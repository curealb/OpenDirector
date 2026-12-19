import { createElement } from "react";
import type { CanvasNode } from "../../apps/web/src/features/providers/model";
import { createRoot } from "react-dom/client";
import type { ChatMessage } from "../../apps/web/src/backend/chat";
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
