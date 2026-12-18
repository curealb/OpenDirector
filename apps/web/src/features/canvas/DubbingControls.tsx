import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import type { GenerationSettings } from "../providers/model";
import { CanvasIcon } from "./CanvasIcon";
import { ComposerPopover } from "./ComposerPopover";
import { useI18n } from "../../i18n/I18nProvider";
import type { MessageKey } from "../../i18n/types";
import {
  DUBBING_LANGUAGES,
  defaultDubbingTargetLanguage,
  validDubbingLanguage,
} from "../media-tools/audioTask";

interface DubbingOption {
  value: string;
  label: string;
  title?: string;
}

type ListBounds =
  | { side: "left" | "right"; left: number; top: number; maxHeight: number }
  | { side: null; above: boolean; maxHeight: number };

function DubbingListbox({
  label,
  ariaLabel,
  value,
  options,
  disabled,
  onChoose,
}: {
  label: string;
  ariaLabel: string;
  value: string;
  options: readonly DubbingOption[];
  disabled: boolean;
  onChoose: (value: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [bounds, setBounds] = useState<ListBounds | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const closeTimer = useRef<number | undefined>(undefined);
  const cancelClose = () => window.clearTimeout(closeTimer.current);
  const closeSoon = () => {
    cancelClose();
    closeTimer.current = window.setTimeout(() => setOpen(false), 180);
  };
  const openNow = () => {
    if (disabled) return;
    cancelClose();
    setOpen(true);
  };
  const closeNow = () => {
    cancelClose();
    setOpen(false);
  };

  useEffect(() => cancelClose, []);
  useEffect(() => {
    if (!disabled) return;
    closeNow();
  }, [disabled]);
  useEffect(() => {
    if (!open) return;
    const dismiss = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (rootRef.current?.contains(target)) return;
      setOpen(false);
    };
    document.addEventListener("pointerdown", dismiss, true);
    return () => document.removeEventListener("pointerdown", dismiss, true);
  }, [open]);
  useLayoutEffect(() => {
    if (!open) return;
    let frame = 0;
    let applied = "";
    const update = () => {
      const trigger = triggerRef.current;
      const menu = menuRef.current;
      const field = rootRef.current;
      if (trigger && menu && field) {
        const triggerRect = trigger.getBoundingClientRect();
        const fieldRect = field.getBoundingClientRect();
        const scale =
          menu.offsetWidth && menu.getBoundingClientRect().width
            ? menu.getBoundingClientRect().width / menu.offsetWidth
            : 1;
        const margin = 12;
        const gap = 8;
        const full = Math.min(220, menu.scrollHeight + 2);
        const panel = field.closest<HTMLElement>(".cw-dubbing-panel");
        let next: ListBounds | null = null;
        if (panel) {
          const panelRect = panel.getBoundingClientRect();
          const width = menu.offsetWidth || 160;
          const spaceRight =
            (window.innerWidth - margin - panelRect.right) / scale;
          const spaceLeft = (panelRect.left - margin) / scale;
          if (spaceRight >= width || spaceLeft >= width) {
            const side =
              spaceRight >= width && spaceRight >= spaceLeft ? "right" : "left";
            const left =
              side === "right"
                ? (panelRect.right + gap - fieldRect.left) / scale
                : (panelRect.left - gap - fieldRect.left) / scale - width;
            const maxHeight = Math.max(
              26,
              Math.min(full, (window.innerHeight - margin * 2) / scale),
            );
            const topScreen = Math.max(
              margin,
              Math.min(
                triggerRect.top,
                window.innerHeight - margin - maxHeight * scale,
              ),
            );
            next = {
              side,
              left,
              top: (topScreen - fieldRect.top) / scale,
              maxHeight,
            };
          }
        }
        if (!next) {
          const below = (window.innerHeight - triggerRect.bottom - 14) / scale;
          const above = (triggerRect.top - 38) / scale;
          const flip = below < full && above > below;
          const room = flip ? above : below;
          const rows = Math.max(1, Math.floor((room - 9) / 26));
          next = {
            side: null,
            above: flip,
            maxHeight: Math.min(full, rows * 26 + 9),
          };
        }
        const key = JSON.stringify(next);
        if (key !== applied) {
          applied = key;
          setBounds(next);
        }
      }
      frame = requestAnimationFrame(update);
    };
    update();
    return () => cancelAnimationFrame(frame);
  }, [open]);

  const selected = options.find((option) => option.value === value);
  const choose = (option: DubbingOption) => {
    onChoose(option.value);
    closeNow();
    triggerRef.current?.focus({ preventScroll: true });
  };
  const moveFocus = (event: KeyboardEvent) => {
    if (!open) return;
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const items = [
      ...(menuRef.current?.querySelectorAll<HTMLButtonElement>(
        ".cw-dubbing-select-option",
      ) ?? []),
    ];
    if (!items.length) return;
    event.preventDefault();
    const index = items.indexOf(document.activeElement as HTMLButtonElement);
    const step = event.key === "ArrowDown" ? 1 : -1;
    const next =
      index < 0
        ? step > 0
          ? 0
          : items.length - 1
        : (index + step + items.length) % items.length;
    items[next].focus({ preventScroll: true });
  };

  return (
    <div
      ref={rootRef}
      className="cw-dubbing-field"
      onPointerEnter={cancelClose}
      onPointerLeave={(event) => {
        if (event.pointerType === "touch") return;
        closeSoon();
      }}
      onBlur={(event) => {
        const next = event.relatedTarget;
        if (next instanceof HTMLElement && rootRef.current?.contains(next))
          return;
        closeNow();
      }}
      onKeyDown={moveFocus}
    >
      <span>{label}</span>
      <button
        type="button"
        ref={triggerRef}
        className="cw-dubbing-select-trigger"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel}
        title={selected?.title}
        disabled={disabled}
        onPointerEnter={(event) => {
          if (event.pointerType === "touch") return;
          openNow();
        }}
        onClick={openNow}
      >
        <span className="cw-dubbing-select-value">{selected?.label}</span>
        <CanvasIcon
          name="chevronDown"
          size={12}
          className={open ? "is-open" : undefined}
        />
      </button>
      {open && (
        <div
          ref={menuRef}
          className={`cw-dubbing-select-menu${
            bounds?.side
              ? " is-side"
              : bounds?.side === null && bounds.above
                ? " is-above"
                : ""
          }`}
          role="listbox"
          aria-label={ariaLabel}
          style={
            bounds?.side
              ? {
                  left: bounds.left,
                  top: bounds.top,
                  maxHeight: bounds.maxHeight,
                }
              : bounds
                ? { maxHeight: bounds.maxHeight }
                : undefined
          }
        >
          {options.map((option) => (
            <button
              key={option.value || "auto"}
              type="button"
              role="option"
              aria-selected={option.value === value}
              className="cw-dubbing-select-option"
              title={option.title}
              onClick={() => choose(option)}
            >
              <CanvasIcon
                name="check"
                size={12}
                className="cw-dubbing-select-check"
              />
              <span className="cw-dubbing-select-label">{option.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export function DubbingControls({
  composer,
  settings,
  disabled,
  open: openProp,
  onOpenChange,
  updateSettings,
}: {
  composer: HTMLElement | null;
  settings: GenerationSettings;
  disabled: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  updateSettings: (patch: Partial<GenerationSettings>) => void;
}) {
  const { t } = useI18n();
  const [localOpen, setLocalOpen] = useState(false);
  const open = openProp ?? localOpen;
  const changeOpenRef = useRef<(open: boolean) => void>(() => {});
  changeOpenRef.current = (next: boolean) => {
    if (openProp === undefined) setLocalOpen(next);
    onOpenChange?.(next);
  };
  const triggerRef = useRef<HTMLButtonElement>(null);
  const closeTimer = useRef<number | undefined>(undefined);

  const cancelClose = () => window.clearTimeout(closeTimer.current);
  const closeSoon = () => {
    cancelClose();
    closeTimer.current = window.setTimeout(() => {
      const active = document.activeElement;
      if (active instanceof HTMLElement && active.closest(".cw-dubbing-panel"))
        return;
      changeOpenRef.current(false);
    }, 180);
  };

  useEffect(() => cancelClose, []);
  useEffect(() => {
    if (!disabled) return;
    cancelClose();
    changeOpenRef.current(false);
  }, [disabled]);

  const source = validDubbingLanguage(settings.sourceLanguage);
  const target =
    validDubbingLanguage(settings.targetLanguage) ??
    defaultDubbingTargetLanguage(source);
  const languageLabel = (language: string) =>
    t(`generation.language.${language}` as MessageKey);
  const subtitlesEnabled = settings.generateSubtitles !== false;
  const resultSubtitleOptions: DubbingOption[] = [
    { value: "on", label: t("generation.dubbing.resultSubtitleOn") },
    { value: "off", label: t("generation.dubbing.resultSubtitleOff") },
  ];
  const sourceOptions: DubbingOption[] = [
    {
      value: "",
      label: t("generation.dubbing.sourceLanguagePlaceholder"),
    },
    ...DUBBING_LANGUAGES.map((language) => ({
      value: language,
      label: languageLabel(language),
    })),
  ];
  const targetOptions: DubbingOption[] = DUBBING_LANGUAGES.map((language) => ({
    value: language,
    label: languageLabel(language),
  }));
  const changeSource = (value: string) => {
    const nextSource = validDubbingLanguage(value);
    let nextTarget =
      validDubbingLanguage(settings.targetLanguage) ??
      defaultDubbingTargetLanguage(nextSource);
    if (nextTarget === nextSource)
      nextTarget = defaultDubbingTargetLanguage(nextSource);
    updateSettings({
      sourceLanguage: nextSource,
      targetLanguage: nextTarget,
    });
  };

  return (
    <>
      <button
        type="button"
        ref={triggerRef}
        className={`cw-dubbing-trigger nodrag${open ? " cw-is-active" : ""}`}
        aria-label={t("generation.dubbing.options")}
        aria-haspopup="dialog"
        aria-expanded={open}
        title={t("generation.dubbing.options")}
        disabled={disabled}
        onPointerEnter={(event) => {
          if (disabled || event.pointerType === "touch") return;
          cancelClose();
          changeOpenRef.current(true);
        }}
        onPointerLeave={closeSoon}
        onFocus={() => {
          if (!disabled) changeOpenRef.current(true);
        }}
        onBlur={(event) => {
          const next = event.relatedTarget;
          if (
            next instanceof HTMLElement &&
            (event.currentTarget.contains(next) ||
              next.closest(".cw-dubbing-panel"))
          )
            return;
          changeOpenRef.current(false);
        }}
        onClick={() => changeOpenRef.current(true)}
      >
        <CanvasIcon name="audio" size={14} />
        <span className="cw-dubbing-trigger-label">
          {source
            ? languageLabel(source)
            : t("generation.dubbing.sourceLanguagePlaceholder")}
          {" → "}
          {languageLabel(target)}
        </span>
        <CanvasIcon name="chevronDown" size={12} />
      </button>
      {open && (
        <ComposerPopover
          anchor={triggerRef.current}
          composer={composer}
          className="cw-dubbing-popover"
          label={t("generation.dubbing.options")}
          placement="above-anchor"
          measure="box"
          onClose={() => changeOpenRef.current(false)}
        >
          <div
            className="cw-dubbing-panel"
            onPointerEnter={cancelClose}
            onPointerLeave={closeSoon}
          >
            <strong className="cw-dubbing-panel-title">
              {t("generation.dubbing.options")}
            </strong>
            <DubbingListbox
              label={t("generation.dubbing.sourceLanguage")}
              ariaLabel={t("generation.dubbing.sourceLanguage")}
              value={settings.sourceLanguage ?? ""}
              options={sourceOptions}
              disabled={disabled}
              onChoose={changeSource}
            />
            <DubbingListbox
              label={t("generation.dubbing.targetLanguage")}
              ariaLabel={t("generation.dubbing.targetLanguage")}
              value={target}
              options={targetOptions}
              disabled={disabled}
              onChoose={(value) =>
                updateSettings({ targetLanguage: validDubbingLanguage(value) })
              }
            />
            <DubbingListbox
              label={t("generation.dubbing.resultSubtitle")}
              ariaLabel={t("generation.dubbing.resultSubtitle")}
              value={subtitlesEnabled ? "on" : "off"}
              options={resultSubtitleOptions}
              disabled={disabled}
              onChoose={(value) =>
                updateSettings({
                  generateSubtitles: value === "off" ? false : undefined,
                })
              }
            />
            <p className="cw-dubbing-hint">
              {t(
                subtitlesEnabled
                  ? "generation.dubbing.resultSubtitleHint"
                  : "generation.dubbing.resultSubtitleOffHint",
                { language: languageLabel(target) },
              )}
            </p>
          </div>
        </ComposerPopover>
      )}
    </>
  );
}
