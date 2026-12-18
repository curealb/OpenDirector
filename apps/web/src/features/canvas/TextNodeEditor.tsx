import { useLayoutEffect, useRef, type TextareaHTMLAttributes } from "react";

export interface TextSelection {
  start: number;
  end: number;
  direction: "forward" | "backward" | "none";
  scrollTop: number;
  reveal?: boolean;
}
export type TextSelections = Map<string, TextSelection>;

function sceneScrollTop(area: HTMLTextAreaElement, start: number) {
  if (!start || area.scrollHeight <= area.clientHeight) return 0;
  const probe = area.cloneNode(false) as HTMLTextAreaElement;
  const style = getComputedStyle(area);
  Object.assign(probe.style, {
    position: "absolute",
    visibility: "hidden",
    height: "0",
    overflow: "hidden",
    width: `${area.clientWidth + parseFloat(style.borderLeftWidth) + parseFloat(style.borderRightWidth)}px`,
  });
  probe.value = area.value.slice(0, start) + "\u200b";
  area.after(probe);
  const height = probe.scrollHeight;
  probe.remove();
  return Math.max(
    0,
    height -
      parseFloat(style.paddingTop) -
      parseFloat(style.paddingBottom) -
      2 * parseFloat(style.lineHeight),
  );
}

export function TextNodeEditor({
  id,
  locked,
  selections,
  onUpdate,
  ...props
}: {
  id: string;
  locked: boolean;
  selections: TextSelections;
  onUpdate: (text: string) => void;
} & Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "id" | "onChange">) {
  const input = useRef<HTMLTextAreaElement>(null);
  const remember = (area: HTMLTextAreaElement) =>
    selections.set(id, {
      start: area.selectionStart,
      end: area.selectionEnd,
      direction: area.selectionDirection,
      scrollTop: area.scrollTop,
    });
  useLayoutEffect(() => {
    const area = input.current!;
    const saved = selections.get(id);
    area.focus({ preventScroll: true });
    if (saved) {
      area.setSelectionRange(saved.start, saved.end, saved.direction);
      area.scrollTop = saved.reveal
        ? sceneScrollTop(area, saved.start)
        : saved.scrollTop;
    }
    return () => {
      remember(area);
    };
  }, [id, selections]);
  return (
    <textarea
      {...props}
      ref={input}
      readOnly={locked}
      spellCheck={false}
      onSelect={(event) => remember(event.currentTarget)}
      onScroll={(event) => remember(event.currentTarget)}
      onChange={(event) => {
        remember(event.currentTarget);
        if (!locked) onUpdate(event.currentTarget.value);
      }}
    />
  );
}
