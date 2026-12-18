import { useEffect, useRef, type KeyboardEvent } from "react";
import type { AudioTask } from "../media-tools/audioTask";
import { CanvasIcon } from "./CanvasIcon";
import { ComposerPopover } from "./ComposerPopover";
import { useI18n } from "../../i18n/I18nProvider";
import type { MessageKey } from "../../i18n/types";

export function AudioTaskPicker({
  composer,
  tasks,
  value,
  disabled,
  open,
  onOpenChange,
  onChange,
}: {
  composer: HTMLElement | null;
  tasks: readonly AudioTask[];
  value: AudioTask;
  disabled: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onChange: (task: AudioTask) => void;
}) {
  const { t } = useI18n();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const closeTimer = useRef<number | undefined>(undefined);
  const closeRef = useRef(onOpenChange);
  closeRef.current = onOpenChange;
  const label = t("generation.audioTask");

  const cancelClose = () => window.clearTimeout(closeTimer.current);
  const closeSoon = () => {
    cancelClose();
    closeTimer.current = window.setTimeout(() => {
      const active = document.activeElement;
      if (active instanceof HTMLElement && active.closest(".cw-task-menu"))
        return;
      closeRef.current(false);
    }, 180);
  };

  useEffect(() => cancelClose, []);
  useEffect(() => {
    if (!disabled) return;
    cancelClose();
    closeRef.current(false);
  }, [disabled]);

  const focusOptions = (last: boolean) => {
    requestAnimationFrame(() => {
      const options = document.querySelectorAll<HTMLButtonElement>(
        ".cw-task-popover .cw-task-option",
      );
      options[last ? options.length - 1 : 0]?.focus();
    });
  };

  const moveFocus = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const options = [
      ...(event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>(
        ".cw-task-option",
      ) ?? []),
    ];
    const index = options.indexOf(event.currentTarget);
    const step = event.key === "ArrowDown" ? 1 : -1;
    options[(index + step + options.length) % options.length]?.focus();
  };

  return (
    <>
      <button
        type="button"
        ref={triggerRef}
        className={`cw-task-trigger nodrag${open ? " cw-is-active" : ""}`}
        aria-label={label}
        aria-haspopup="listbox"
        aria-expanded={open}
        title={label}
        disabled={disabled}
        onPointerEnter={(event) => {
          if (disabled || event.pointerType === "touch") return;
          cancelClose();
          onOpenChange(true);
        }}
        onPointerLeave={closeSoon}
        onFocus={() => {
          if (!disabled) onOpenChange(true);
        }}
        onBlur={(event) => {
          const next = event.relatedTarget;
          if (
            next instanceof HTMLElement &&
            (event.currentTarget.contains(next) || next.closest(".cw-task-menu"))
          )
            return;
          onOpenChange(false);
        }}
        onClick={() => onOpenChange(!open)}
        onKeyDown={(event) => {
          if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
          event.preventDefault();
          onOpenChange(true);
          focusOptions(event.key === "ArrowUp");
        }}
      >
        <CanvasIcon name="audio" size={14} />
        <span className="cw-task-trigger-label">
          {t(`generation.audioTask.${value}` as MessageKey)}
        </span>
        <CanvasIcon name="chevronDown" size={12} />
      </button>
      {open && (
        <ComposerPopover
          anchor={triggerRef.current}
          composer={composer}
          className="cw-task-popover"
          label={label}
          placement="above-anchor"
          onClose={() => onOpenChange(false)}
        >
          <div
            className="cw-task-menu"
            role="listbox"
            aria-label={label}
            onPointerEnter={cancelClose}
            onPointerLeave={closeSoon}
          >
            {tasks.map((task) => (
              <button
                key={task}
                type="button"
                role="option"
                aria-selected={task === value}
                className={`cw-task-option${task === value ? " is-selected" : ""}`}
                disabled={disabled}
                onKeyDown={moveFocus}
                onClick={() => {
                  onChange(task);
                  triggerRef.current?.focus({ preventScroll: true });
                  onOpenChange(false);
                }}
              >
                <span>{t(`generation.audioTask.${task}` as MessageKey)}</span>
                {task === value && <CanvasIcon name="check" size={14} />}
              </button>
            ))}
          </div>
        </ComposerPopover>
      )}
    </>
  );
}
