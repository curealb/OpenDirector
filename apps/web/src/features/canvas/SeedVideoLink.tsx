import { useEffect, useRef, useState } from "react";
import { CanvasIcon } from "./CanvasIcon";
import { ComposerPopover } from "./ComposerPopover";
import { useI18n } from "../../i18n/I18nProvider";
import { validPublicVideoUrl } from "../media-tools/audioTask";
import { linkHost, linkTitle } from "./videoLinkLabel";

export function SeedVideoLink({
  composer,
  value,
  connectedVideo,
  required = false,
  disabled,
  open: openProp,
  onOpenChange,
  onChange,
}: {
  composer: HTMLElement | null;
  value?: string;
  connectedVideo: boolean;
  required?: boolean;
  disabled: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  onChange: (value: string | undefined) => void;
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
  const [draft, setDraft] = useState(value ?? "");
  const [invalid, setInvalid] = useState(false);

  const cancelClose = () => window.clearTimeout(closeTimer.current);
  const closeSoon = () => {
    cancelClose();
    closeTimer.current = window.setTimeout(() => {
      const active = document.activeElement;
      if (active instanceof HTMLElement && active.closest(".cw-video-link-panel"))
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
  useEffect(() => {
    if (!open) return;
    setDraft(value ?? "");
    setInvalid(false);
  }, [open, value]);
  const host = linkHost(value);
  const apply = () => {
    const link = validPublicVideoUrl(draft);
    if (!link) {
      setInvalid(true);
      return;
    }
    onChange(link);
    changeOpenRef.current(false);
  };
  const clear = () => {
    onChange(undefined);
    setDraft("");
    setInvalid(false);
    changeOpenRef.current(false);
  };

  if (connectedVideo && !value) return null;

  return (
    <>
      <button
        type="button"
        ref={triggerRef}
        className={`cw-video-link-trigger nodrag${open ? " cw-is-active" : ""}${value ? " cw-has-value" : ""}`}
        aria-label={t("generation.videoLink.options")}
        aria-haspopup="dialog"
        aria-expanded={open}
        title={linkTitle(value, t("generation.videoLink.options"))}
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
              next.closest(".cw-video-link-panel"))
          )
            return;
          changeOpenRef.current(false);
        }}
        onClick={() => changeOpenRef.current(!open)}
      >
        <CanvasIcon name="video" size={14} />
        <span className="cw-video-link-trigger-label">
          {host ?? t("generation.videoLink.options")}
        </span>
        <CanvasIcon name="chevronDown" size={12} />
      </button>
      {open && (
        <ComposerPopover
          anchor={triggerRef.current}
          composer={composer}
          className="cw-video-link-popover"
          label={t("generation.videoLink.options")}
          placement="above-anchor"
          onClose={() => changeOpenRef.current(false)}
        >
          <form
            className="cw-video-link-panel"
            onPointerEnter={cancelClose}
            onPointerLeave={closeSoon}
            onSubmit={(event) => {
              event.preventDefault();
              apply();
            }}
          >
            <strong className="cw-video-link-panel-title">
              {t("generation.videoLink.options")}
            </strong>
            <p className="cw-video-link-hint">
              {connectedVideo
                ? t("generation.videoLink.connected")
                : !value && required
                  ? t("generation.videoLink.requireSource")
                  : t("generation.videoLink.hint")}
            </p>
            <input
              type="url"
              className={`cw-video-link-input${invalid ? " cw-is-invalid" : ""}`}
              aria-label={t("generation.videoLink.options")}
              aria-invalid={invalid || undefined}
              placeholder={t("generation.videoLink.placeholder")}
              value={draft}
              disabled={disabled || connectedVideo}
              spellCheck={false}
              onChange={(event) => {
                setDraft(event.target.value);
                setInvalid(false);
              }}
            />
            {invalid && (
              <p className="cw-video-link-error" role="alert">
                {t("generation.videoLink.invalid")}
              </p>
            )}
            <div className="cw-video-link-actions">
              {value && (
                <button
                  type="button"
                  className="cw-video-link-secondary"
                  disabled={disabled}
                  onClick={clear}
                >
                  {t("generation.videoLink.clear")}
                </button>
              )}
              <button
                type="submit"
                className="cw-video-link-primary"
                disabled={disabled || connectedVideo || !draft.trim()}
              >
                {t("generation.videoLink.apply")}
              </button>
            </div>
          </form>
        </ComposerPopover>
      )}
    </>
  );
}
