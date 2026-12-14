import { useEffect, useRef, type KeyboardEvent } from "react";
import { CanvasIcon } from "./CanvasIcon";
import { ComposerPopover } from "./ComposerPopover";

export interface SeedVoiceOption {
  id: string;
  label: string;
  selected: boolean;
  disabled?: boolean;
}

export function SeedVoicePicker({
  composer,
  label,
  options,
  disabled,
  open,
  onOpenChange,
  onSelect,
  onOpenLibrary,
}: {
  composer: HTMLElement | null;
  label: string;
  options: readonly SeedVoiceOption[];
  disabled: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSelect: (value: string) => void;
  onOpenLibrary: (anchor: HTMLElement) => void;
}) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const closeTimer = useRef<number | undefined>(undefined);
  const closeRef = useRef(onOpenChange);
  closeRef.current = onOpenChange;
  const selected = options.find((option) => option.selected);
  const triggerLabel = selected?.label ?? label;

  const cancelClose = () => window.clearTimeout(closeTimer.current);
  const closeSoon = () => {
    cancelClose();
    closeTimer.current = window.setTimeout(() => {
      const active = document.activeElement;
      if (active instanceof HTMLElement && active.closest(".cw-seed-voice-menu"))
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
      const items = document.querySelectorAll<HTMLButtonElement>(
        ".cw-seed-voice-popover .cw-task-option",
      );
      items[last ? items.length - 1 : 0]?.focus();
    });
  };

  const moveFocus = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const items = [
      ...(event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>(
        ".cw-task-option",
      ) ?? []),
    ];
    const index = items.indexOf(event.currentTarget);
    const step = event.key === "ArrowDown" ? 1 : -1;
    items[(index + step + items.length) % items.length]?.focus();
  };

  const choose = (option: SeedVoiceOption) => {
    if (option.id === "__library__") {
      if (triggerRef.current) onOpenLibrary(triggerRef.current);
      onOpenChange(false);
      return;
    }
    onSelect(option.id);
    triggerRef.current?.focus({ preventScroll: true });
    onOpenChange(false);
  };

  return (
    <>
      <button
        type="button"
        ref={triggerRef}
        className={`cw-voice-pick-trigger nodrag${open ? " cw-is-active" : ""}`}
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
            (event.currentTarget.contains(next) ||
              next.closest(".cw-seed-voice-menu"))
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
        <span className="cw-voice-pick-label">{triggerLabel}</span>
        <CanvasIcon name="chevronDown" size={12} />
      </button>
      {open && (
        <ComposerPopover
          anchor={triggerRef.current}
          composer={composer}
          className="cw-task-popover cw-seed-voice-popover"
          label={label}
          placement="above-anchor"
          onClose={() => onOpenChange(false)}
        >
          <div
            className="cw-task-menu cw-seed-voice-menu"
            role="listbox"
            aria-label={label}
            onPointerEnter={cancelClose}
            onPointerLeave={closeSoon}
          >
            {options.map((option) => (
              <button
                key={option.id || "__default__"}
                type="button"
                role="option"
                aria-selected={option.selected}
                className={`cw-task-option${option.selected ? " is-selected" : ""}`}
                disabled={disabled || option.disabled}
                onKeyDown={moveFocus}
                onClick={() => choose(option)}
              >
                <span>{option.label}</span>
                {option.selected && <CanvasIcon name="check" size={14} />}
              </button>
            ))}
          </div>
        </ComposerPopover>
      )}
    </>
  );
}
