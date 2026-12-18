import { useCallback, useLayoutEffect, useRef } from "react";
import { createPortal } from "react-dom";

function previewLimit() {
  return {
    width: Math.min(window.innerWidth * 0.46, 452),
    height: Math.min(window.innerHeight * 0.68, 552),
  };
}

export function WorkshopThumbPreview({
  src,
  alt,
  anchor,
}: {
  src: string;
  alt: string;
  anchor: DOMRect;
}) {
  const panel = useRef<HTMLDivElement>(null);
  const place = useCallback(() => {
    const element = panel.current;
    if (!element) return;
    const bounds = element.getBoundingClientRect();
    const gap = 12;
    const rightOf = anchor.right + gap;
    const leftOf = anchor.left - bounds.width - gap;
    const left =
      rightOf + bounds.width <= window.innerWidth - gap ? rightOf : leftOf;
    element.style.left = `${Math.round(
      Math.max(gap, Math.min(left, window.innerWidth - bounds.width - gap)),
    )}px`;
    element.style.top = `${Math.round(
      Math.max(
        gap,
        Math.min(
          anchor.top + anchor.height / 2 - bounds.height / 2,
          window.innerHeight - bounds.height - gap,
        ),
      ),
    )}px`;
  }, [anchor]);
  useLayoutEffect(place, [place, src]);
  const fit = (image: HTMLImageElement) => {
    if (!image.naturalWidth || !image.naturalHeight) return;
    const limit = previewLimit();
    const scale = Math.min(
      1,
      limit.width / image.naturalWidth,
      limit.height / image.naturalHeight,
    );
    image.style.width = `${Math.round(image.naturalWidth * scale)}px`;
    image.style.height = `${Math.round(image.naturalHeight * scale)}px`;
    place();
  };
  return createPortal(
    <div ref={panel} className="cw-ws-thumb-preview" role="tooltip" aria-hidden="true">
      <img
        src={src}
        alt={alt}
        ref={(image) => {
          if (image?.complete) fit(image);
        }}
        onLoad={(event) => fit(event.currentTarget)}
      />
    </div>,
    document.body,
  );
}
