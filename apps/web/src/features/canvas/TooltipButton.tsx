import {
  createContext,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import "./tooltips.css";

type TooltipSide = "top" | "bottom" | "left" | "right" | "bottom-right";
const TooltipContext = createContext<{
  claim: (dismiss: () => void) => void;
  release: (dismiss: () => void) => void;
  delay: number;
} | null>(null);

export function TooltipProvider({ children, delay = 200 }: { children: ReactNode; delay?: number }) {
  const current = useRef<(() => void) | undefined>(undefined);
  const value = useMemo(() => ({
    delay,
    claim(dismiss: () => void) {
      if (current.current === dismiss) return;
      current.current?.();
      current.current = dismiss;
    },
    release(dismiss: () => void) {
      if (current.current === dismiss) current.current = undefined;
    },
  }), [delay]);
  return (
    <TooltipContext.Provider value={value}>
      {children}
    </TooltipContext.Provider>
  );
}

/** Shared by icon controls; a portal keeps labels out of clipped/zoomed canvases. */
export function TooltipButton({
  label,
  shortcut,
  tooltipSide = "top",
  tooltipAnchorSelector,
  tooltipCompact = false,
  tooltipDelay,
  showTooltip = true,
  children,
  onPointerEnter,
  onPointerLeave,
  onFocus,
  onBlur,
  onClick,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  label: string;
  shortcut?: string;
  tooltipSide?: TooltipSide;
  /** Anchor to a child icon when the button also contains a wider label. */
  tooltipAnchorSelector?: string;
  tooltipCompact?: boolean;
  tooltipDelay?: number;
  /** Off when the button already shows its label as text. */
  showTooltip?: boolean;
}) {
  const id = useId();
  const context = useContext(TooltipContext);
  if (!context) throw new Error("TooltipButton requires TooltipProvider");
  const { claim, release, delay } = context;
  const button = useRef<HTMLButtonElement>(null);
  const tooltip = useRef<HTMLDivElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [pending, setPending] = useState(false);
  const [open, setOpen] = useState(false);
  const clearTimer = () => {
    clearTimeout(timer.current);
    timer.current = undefined;
    setPending(false);
  };
  const dismiss = useMemo(() => () => {
    clearTimeout(timer.current);
    timer.current = undefined;
    setPending(false);
    setOpen(false);
  }, []);
  const close = () => {
    dismiss();
    release(dismiss);
  };
  const show = (delay: number) => {
    clearTimer();
    if (!showTooltip) return;
    claim(dismiss);
    if (delay) {
      setPending(true);
      timer.current = setTimeout(() => {
        timer.current = undefined;
        setPending(false);
        setOpen(true);
      }, delay);
    } else setOpen(true);
  };
  useEffect(
    () => () => {
      clearTimeout(timer.current);
      release(dismiss);
    },
    [dismiss, release],
  );
  useLayoutEffect(() => {
    if (!open || !button.current || !tooltip.current) return;
    const anchorElement = tooltipAnchorSelector
      ? button.current.querySelector(tooltipAnchorSelector)
      : null;
    const anchor = (anchorElement ?? button.current).getBoundingClientRect();
    const tip = tooltip.current.getBoundingClientRect();
    const corner = tooltipSide === "bottom-right";
    const gap = corner ? 4 : 12;
    const padding = 12;
    let side = corner ? "right" : tooltipSide;
    if (side === "top" && anchor.top < tip.height + gap + padding)
      side = "bottom";
    if (
      side === "bottom" &&
      anchor.bottom + tip.height + gap > innerHeight - padding
    )
      side = "top";
    if (side === "left" && anchor.left < tip.width + gap + padding)
      side = "right";
    if (
      side === "right" &&
      anchor.right + tip.width + gap > innerWidth - padding
    )
      side = "left";
    const x =
      side === "left"
        ? anchor.left - gap - tip.width
        : side === "right"
          ? (corner ? anchor.left + anchor.width / 2 : anchor.right) + gap
          : anchor.left + (anchor.width - tip.width) / 2;
    const y = corner
      ? anchor.bottom + 2
      : side === "top"
        ? anchor.top - gap - tip.height
        : side === "bottom"
          ? anchor.bottom + gap
          : anchor.top + (anchor.height - tip.height) / 2;
    tooltip.current.style.left = `${Math.max(padding, Math.min(innerWidth - tip.width - padding, x))}px`;
    tooltip.current.style.top = `${Math.max(padding, Math.min(innerHeight - tip.height - padding, y))}px`;
  }, [
    open,
    label,
    shortcut,
    tooltipSide,
    tooltipAnchorSelector,
    tooltipCompact,
  ]);
  useEffect(() => {
    if (!open && !pending) return;
    const hide = () => {
      dismiss();
      release(dismiss);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (open) {
        event.preventDefault();
        event.stopPropagation();
      }
      hide();
    };
    window.addEventListener("keydown", escape, true);
    window.addEventListener("pointerdown", hide, true);
    window.addEventListener("blur", hide);
    window.addEventListener("resize", hide);
    window.addEventListener("scroll", hide, true);
    return () => {
      window.removeEventListener("keydown", escape, true);
      window.removeEventListener("pointerdown", hide, true);
      window.removeEventListener("blur", hide);
      window.removeEventListener("resize", hide);
      window.removeEventListener("scroll", hide, true);
    };
  }, [open, pending, dismiss, release]);

  return (
    <>
      <button
        {...props}
        ref={button}
        type={props.type ?? "button"}
        aria-label={props["aria-label"] ?? label}
        aria-describedby={
          [props["aria-describedby"], open ? id : ""]
            .filter(Boolean)
            .join(" ") || undefined
        }
        onPointerEnter={(event) => {
          onPointerEnter?.(event);
          if (event.pointerType !== "touch" && !event.buttons)
            show(tooltipDelay ?? delay);
        }}
        onPointerLeave={(event) => {
          onPointerLeave?.(event);
          close();
        }}
        onFocus={(event) => {
          onFocus?.(event);
          if (event.currentTarget.matches(":focus-visible")) show(0);
        }}
        onBlur={(event) => {
          onBlur?.(event);
          close();
        }}
        onPointerDownCapture={close}
        onClick={(event) => {
          close();
          onClick?.(event);
        }}
      >
        {children}
      </button>
      {open &&
        createPortal(
          <div
            ref={tooltip}
            id={id}
            role="tooltip"
            className={`cw-tooltip${tooltipCompact ? " is-compact" : ""}`}
          >
            <span>{label}</span>
            {shortcut && <kbd>{shortcut}</kbd>}
          </div>,
          document.body,
        )}
    </>
  );
}

export function TooltipRegion({
  label,
  side = "top",
  className,
  children,
}: {
  label: string;
  side?: "top" | "bottom";
  className?: string;
  children: ReactNode;
}) {
  const id = useId();
  const context = useContext(TooltipContext);
  const region = useRef<HTMLSpanElement>(null);
  const tooltip = useRef<HTMLDivElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [open, setOpen] = useState(false);
  const dismiss = useMemo(() => () => {
    clearTimeout(timer.current);
    timer.current = undefined;
    setOpen(false);
  }, []);
  useEffect(
    () => () => {
      clearTimeout(timer.current);
      context?.release(dismiss);
    },
    [context, dismiss],
  );
  useLayoutEffect(() => {
    if (!open || !region.current || !tooltip.current) return;
    const anchor = region.current.getBoundingClientRect();
    const tip = tooltip.current.getBoundingClientRect();
    const gap = 10;
    const padding = 12;
    let place = side;
    if (place === "top" && anchor.top < tip.height + gap + padding)
      place = "bottom";
    if (place === "bottom" && anchor.bottom + gap + tip.height > innerHeight - padding)
      place = "top";
    const x = anchor.left + (anchor.width - tip.width) / 2;
    const y =
      place === "top" ? anchor.top - gap - tip.height : anchor.bottom + gap;
    tooltip.current.style.left = `${Math.max(padding, Math.min(innerWidth - tip.width - padding, x))}px`;
    tooltip.current.style.top = `${Math.max(padding, Math.min(innerHeight - tip.height - padding, y))}px`;
  }, [open, side, label]);
  useEffect(() => {
    if (!open) return;
    const hide = () => {
      dismiss();
      context?.release(dismiss);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") hide();
    };
    window.addEventListener("keydown", escape, true);
    window.addEventListener("pointerdown", hide, true);
    window.addEventListener("resize", hide);
    window.addEventListener("scroll", hide, true);
    return () => {
      window.removeEventListener("keydown", escape, true);
      window.removeEventListener("pointerdown", hide, true);
      window.removeEventListener("resize", hide);
      window.removeEventListener("scroll", hide, true);
    };
  }, [open, dismiss, context]);
  const show = () => {
    if (!label || timer.current) return;
    const delay = context?.delay ?? 200;
    context?.claim(dismiss);
    timer.current = setTimeout(() => {
      timer.current = undefined;
      setOpen(true);
    }, delay);
  };
  return (
    <>
      <span
        ref={region}
        className={className}
        aria-describedby={open ? id : undefined}
        onPointerEnter={(event) => {
          if (event.pointerType !== "touch") show();
        }}
        onPointerLeave={() => {
          dismiss();
          context?.release(dismiss);
        }}
        onFocus={() => show()}
        onBlur={() => {
          dismiss();
          context?.release(dismiss);
        }}
      >
        {children}
      </span>
      {open &&
        createPortal(
          <div ref={tooltip} id={id} role="tooltip" className="cw-tooltip">
            <span>{label}</span>
          </div>,
          document.body,
        )}
    </>
  );
}
