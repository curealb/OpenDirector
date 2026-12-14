import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
  type RefObject,
} from "react";
import {
  ASSISTANT_COLLAPSE_WIDTH,
  readAssistantLayoutPreference,
  saveAssistantLayoutPreference,
} from "./assistantLayoutPreference";
import {
  useFloatingAssistant,
  type AssistantSurface,
  type DockSide,
} from "./useFloatingAssistant";
import type { WorkspaceMode } from "../canvas/workspaceMode";

const DESKTOP_MIN_WIDTH = 320;
const MAX_WIDTH = 720;
const COLLAPSE_AT = ASSISTANT_COLLAPSE_WIDTH;
const GUTTER = 28;

type DockPreference = { width: number | null; side: DockSide };

function readDockPreference(): DockPreference {
  const { width, side } = readAssistantLayoutPreference();
  return { width, side };
}

export function useAssistantLayout(
  root: RefObject<HTMLDivElement | null>,
  open: boolean,
  onCollapse: () => void,
  mode: WorkspaceMode,
  onRestoreOpen: (open: boolean) => void,
) {
  const [dock, setDock] = useState(readDockPreference);
  const { width: preferredWidth, side } = dock;
  const setPreferredWidth = (width: number | null) => setDock(previous => ({ ...previous, width }));
  const resizeDirection = side === "left" ? 1 : -1;
  const [surface, setSurface] = useState<AssistantSurface>(() => ({
    left: 0,
    top: 0,
    width: window.innerWidth,
    height: window.innerHeight,
  }));
  const viewport = surface.width;
  const [dragging, setDragging] = useState(false);
  const drag = useRef<{
    x: number;
    width: number;
    restore: number | null;
  } | null>(null);
  const mobile = viewport <= 700;
  const defaultWidth = Math.max(COLLAPSE_AT + 1, viewport / 3 - GUTTER);
  const minWidth = window.opendirectorDesktop ? DESKTOP_MIN_WIDTH : COLLAPSE_AT;
  const maxWidth = Math.min(
    Math.max(MAX_WIDTH, defaultWidth),
    Math.max(COLLAPSE_AT + 1, viewport - 360 - GUTTER),
  );
  const width = mobile
    ? Math.max(1, viewport - GUTTER)
    : Math.min(Math.max(preferredWidth ?? defaultWidth, minWidth), maxWidth);
  const floatingLayout = useFloatingAssistant(
    mode === "canvas" && open && !mobile,
    surface,
    width,
    side => setDock(previous => ({ ...previous, side })),
  );
  const stop = () => {
    drag.current = null;
    setDragging(false);
  };
  useLayoutEffect(() => {
    const host = root.current;
    if (!host) return;
    // The native project sidebar takes space from the header and both columns.
    const topbar = host.querySelector<HTMLElement>(".cw-topbar");
    if (!topbar) return;
    const measure = () => {
      const bounds = host.getBoundingClientRect();
      const header = topbar.getBoundingClientRect();
      const next = {
        left: header.left - bounds.left,
        top: header.bottom - bounds.top,
        width: topbar.clientWidth,
        height: Math.max(0, bounds.bottom - header.bottom),
      };
      setSurface((previous) =>
        previous.left === next.left &&
        previous.top === next.top &&
        previous.width === next.width &&
        previous.height === next.height
          ? previous
          : next,
      );
    };
    const observer = new ResizeObserver(measure);
    observer.observe(host);
    observer.observe(topbar);
    measure();
    return () => observer.disconnect();
  }, [root]);
  const desktopOpen = useRef(open);
  const wasMobile = useRef(mobile);
  useEffect(() => {
    const leftMobile = wasMobile.current && !mobile;
    wasMobile.current = mobile;
    if (mobile) return;
    if (leftMobile) {
      if (desktopOpen.current !== open) onRestoreOpen(desktopOpen.current);
      return;
    }
    if (dragging) return;
    desktopOpen.current = open;
    saveAssistantLayoutPreference({ width: dock.width, side: dock.side, open });
  }, [dock, open, mobile, dragging, onRestoreOpen]);
  useEffect(() => {
    document.body.classList.toggle("cw-resizing-assistant", dragging);
    return () => document.body.classList.remove("cw-resizing-assistant");
  }, [dragging]);
  useEffect(() => {
    if (!open) stop();
  }, [open]);
  const resize = (next: number, restore = preferredWidth) => {
    if (next <= COLLAPSE_AT) {
      stop();
      setPreferredWidth(restore);
      onCollapse();
    } else setPreferredWidth(Math.min(next, maxWidth));
  };
  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { x: event.clientX, width, restore: preferredWidth };
    setDragging(true);
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (drag.current)
      resize(
        drag.current.width + resizeDirection * (event.clientX - drag.current.x),
        drag.current.restore,
      );
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const next =
      event.key === "Home"
        ? 0
        : event.key === "End"
          ? maxWidth
          : event.key === "ArrowLeft"
            ? width - 10 * resizeDirection
            : event.key === "ArrowRight"
              ? width + 10 * resizeDirection
              : null;
    if (next !== null) {
      event.preventDefault();
      event.stopPropagation();
      resize(next);
    }
  };
  return {
    ...floatingLayout,
    surface,
    preferredWidth,
    side,
    width,
    maxWidth,
    mobile,
    dragging,
    columnWidth:
      open && !mobile && !floatingLayout.floating ? width + GUTTER : 0,
    resizer: {
      onPointerDown,
      onPointerMove,
      onPointerUp: stop,
      onPointerCancel: stop,
      onLostPointerCapture: stop,
      onKeyDown,
      onDoubleClick: () => setPreferredWidth(null),
    },
  };
}
export type AssistantLayout = ReturnType<typeof useAssistantLayout>;
