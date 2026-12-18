import {
  useEffect,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";

const TRACK_MIN_THUMB = 18;

export function WorkshopThumbStrip({
  children,
  className = "cw-ws-thumbs",
}: {
  children: ReactNode;
  className?: string;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const [bar, setBar] = useState({
    overflow: 0,
    view: 0,
    width: 0,
    left: 0,
  });
  const drag = useRef<{ pointerX: number; scrollLeft: number } | undefined>(
    undefined,
  );
  const measure = () => {
    const el = scroller.current;
    if (!el) return;
    const overflow = el.scrollWidth - el.clientWidth;
    if (overflow <= 1) {
      setBar({ overflow: 0, view: el.clientWidth, width: el.clientWidth, left: 0 });
      return;
    }
    setBar({
      overflow,
      view: el.clientWidth,
      width: Math.max(
        TRACK_MIN_THUMB,
        Math.min(el.clientWidth, el.clientWidth * (el.clientWidth / el.scrollWidth)),
      ),
      left: el.scrollLeft,
    });
  };
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    el.addEventListener("scroll", measure);
    return () => {
      observer.disconnect();
      el.removeEventListener("scroll", measure);
    };
  }, [children]);

  const scrollTo = (left: number) => {
    const el = scroller.current;
    if (el)
      el.scrollLeft = Math.max(0, Math.min(left, el.scrollWidth - el.clientWidth));
  };
  const travel = Math.max(0, bar.view - bar.width);
  const offset =
    bar.overflow > 0 ? Math.min(travel, (bar.left * travel) / bar.overflow) : 0;
  const startDrag = (event: ReactPointerEvent<HTMLSpanElement>) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = {
      pointerX: event.clientX,
      scrollLeft: scroller.current?.scrollLeft ?? 0,
    };
  };
  const moveDrag = (event: ReactPointerEvent<HTMLSpanElement>) => {
    const state = drag.current;
    if (!state) return;
    event.preventDefault();
    event.stopPropagation();
    if (travel <= 0) return;
    scrollTo(
      state.scrollLeft + ((event.clientX - state.pointerX) * bar.overflow) / travel,
    );
  };
  const endDrag = (event: ReactPointerEvent<HTMLSpanElement>) => {
    if (!drag.current) return;
    drag.current = undefined;
    event.preventDefault();
    event.stopPropagation();
  };
  const jumpTo = (event: ReactPointerEvent<HTMLDivElement>) => {
    if ((event.target as HTMLElement).closest(".cw-ws-thumbs-thumb")) return;
    event.preventDefault();
    const rect = event.currentTarget.getBoundingClientRect();
    const ratio =
      (event.clientX - rect.left - bar.width / 2) /
      Math.max(1, rect.width - bar.width);
    scrollTo(Math.max(0, Math.min(1, ratio)) * bar.overflow);
  };
  return (
    <div className="cw-ws-thumbs-wrap">
      <div
        ref={scroller}
        className={className}
        onWheel={(event) => {
          const el = scroller.current;
          if (!el || bar.overflow <= 0) return;
          if (Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
          el.scrollLeft += event.deltaY;
          event.preventDefault();
        }}
      >
        {children}
      </div>
      {bar.overflow > 0 && (
        <div className="cw-ws-thumbs-track" onPointerDown={jumpTo}>
          <span
            className="cw-ws-thumbs-thumb"
            style={{
              width: bar.width,
              transform: `translateX(${Math.round(offset)}px)`,
            }}
            onPointerDown={startDrag}
            onPointerMove={moveDrag}
            onPointerUp={endDrag}
            onPointerCancel={endDrag}
            aria-hidden="true"
          />
        </div>
      )}
    </div>
  );
}
