interface Rect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export interface ComposerPreviewSpace {
  left: number;
  right: number;
  top: number;
  mediaLeft: number;
  mediaRight: number;
}

export function anchorInViewport(anchor: Rect, viewport: Rect) {
  return (
    anchor.bottom > viewport.top &&
    anchor.top < viewport.bottom &&
    anchor.right > viewport.left &&
    anchor.left < viewport.right
  );
}

/** Place a composer popover outside its card when there is usable space. */
export function composerPopoverPlacement(
  anchor: Rect,
  composer: Rect,
  size: { width: number; height: number },
  viewport: Rect,
  placement: "outside-composer" | "above-anchor" = "outside-composer",
  preview?: ComposerPreviewSpace,
) {
  const margin = 12;
  const gap = 8;
  const leftEdge = viewport.left + margin;
  const topEdge = viewport.top + margin;
  const rightEdge = viewport.right - margin;
  const bottomEdge = viewport.bottom - margin;
  const maxWidth = Math.max(0, rightEdge - leftEdge);
  const availableHeight = Math.max(0, bottomEdge - topEdge);
  if (preview) {
    const left = Math.max(leftEdge, composer.left + preview.left);
    const right = Math.min(rightEdge, composer.left + preview.right);
    const leftEnd = Math.min(right, composer.left + preview.mediaLeft - margin);
    const rightStart = Math.max(
      left,
      composer.left + preview.mediaRight + margin,
    );
    const room = Math.max(leftEnd - left, right - rightStart);
    const bottom = Math.min(bottomEdge, composer.top - gap);
    const sideHeight =
      bottom - Math.max(topEdge, composer.top + preview.top + gap);

    if (room >= 256 && sideHeight >= 160) {
      const width = Math.min(size.width, room);
      return {
        left: Math.round(
          leftEnd - left >= right - rightStart ? leftEnd - width : rightStart,
        ),
        top: Math.round(bottom - Math.min(size.height, sideHeight)),
        maxWidth: Math.floor(room),
        maxHeight: Math.floor(sideHeight),
      };
    }
  }
  if (preview || placement === "above-anchor") {
    const top = preview ? Math.max(topEdge, composer.top) : topEdge;
    const left = preview ? Math.max(leftEdge, composer.left) : leftEdge;
    const right = preview ? Math.min(rightEdge, composer.right) : rightEdge;
    const limit = Math.max(0, right - left);
    const width = Math.min(size.width, limit);
    const above = Math.min(availableHeight, anchor.top - gap - top);
    const below = bottomEdge - anchor.bottom - gap;
    const placeBelow = preview && below > above;
    const maxHeight = Math.max(0, placeBelow ? below : above);
    const height = Math.min(size.height, maxHeight);
    return {
      left: Math.round(
        Math.max(
          left,
          Math.min((anchor.left + anchor.right - width) / 2, right - width),
        ),
      ),
      top: Math.round(
        placeBelow
          ? anchor.bottom + gap
          : Math.max(top, anchor.top - gap - height),
      ),
      maxWidth: limit,
      maxHeight,
    };
  }
  const above = Math.max(0, composer.top - gap - topEdge);
  const below = Math.max(0, bottomEdge - composer.bottom - gap);
  const placeAbove = size.height <= above || above >= below;
  const outsideSpace = placeAbove ? above : below;
  // A narrow strip beside an oversized composer is not a usable option list.
  // In that case overlay the card and keep the full panel inside the viewport.
  const maxHeight = Math.min(
    availableHeight,
    outsideSpace >= Math.min(size.height, 160) ? outsideSpace : availableHeight,
  );
  const height = Math.min(size.height, maxHeight);
  const width = Math.min(size.width, maxWidth);
  const preferredTop = placeAbove
    ? composer.top - gap - height
    : composer.bottom + gap;
  return {
    left: Math.round(
      Math.max(leftEdge, Math.min(anchor.left, rightEdge - width)),
    ),
    top: Math.round(
      Math.max(topEdge, Math.min(preferredTop, bottomEdge - height)),
    ),
    maxWidth,
    maxHeight,
  };
}
