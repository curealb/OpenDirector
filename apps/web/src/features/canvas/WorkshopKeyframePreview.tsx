import { useEffect, useRef, useState } from "react";
import { useT } from "../../i18n/I18nProvider";
import { CanvasIcon } from "./CanvasIcon";
import { TooltipButton } from "./TooltipButton";
import { WorkshopThumbPreview } from "./WorkshopThumbPreview";

export function WorkshopKeyframePreview({
  thumbnail,
  label,
  busy,
  canRegenerate,
  onOpen,
  onDelete,
  onRegenerate,
}: {
  thumbnail?: string;
  label: string;
  busy: boolean;
  canRegenerate: boolean;
  onOpen: () => Promise<string>;
  onDelete: () => void;
  onRegenerate: () => void;
}) {
  const t = useT();
  const timer = useRef(0);
  const request = useRef(0);
  const [preview, setPreview] = useState<{ src: string; anchor: DOMRect }>();
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => () => {
    window.clearTimeout(timer.current);
    request.current++;
  }, []);

  const show = async (button: HTMLElement) => {
    window.clearTimeout(timer.current);
    const serial = ++request.current;
    setLoading(true);
    setFailed(false);
    try {
      const src = await onOpen();
      if (serial === request.current) setPreview({ src, anchor: button.getBoundingClientRect() });
    } catch {
      if (serial === request.current) setFailed(true);
    } finally {
      if (serial === request.current) setLoading(false);
    }
  };
  const hide = () => {
    window.clearTimeout(timer.current);
    request.current++;
    setPreview(undefined);
    setLoading(false);
    setFailed(false);
  };

  return (
    <div className="cw-ws-keyframe">
      <TooltipButton
        className="cw-ws-keyframe-open"
        label={t("workshop.tip.keyframePreview")}
        aria-label={label}
        onClick={(event) => void show(event.currentTarget)}
        onPointerEnter={(event) => {
          const button = event.currentTarget;
          timer.current = window.setTimeout(() => void show(button), 800);
        }}
        onPointerLeave={hide}
        onBlur={hide}
        onKeyDown={(event) => { if (event.key === "Escape") hide(); }}
      >
        {thumbnail && <img src={thumbnail} alt="" />}
        {loading && <span className="cw-ws-tick-spinner" aria-label={t("workshop.loading")} />}
        {failed && <span role="status" aria-label={t("workshop.keyframePreviewUnavailable")}>!</span>}
      </TooltipButton>
      <div className="cw-ws-keyframe-actions">
        <TooltipButton
          label={t("workshop.deleteKeyframe")}
          aria-label={`${t("workshop.deleteKeyframe")} · ${label}`}
          disabled={busy}
          onClick={onDelete}
        >
          <CanvasIcon name="trash" size={14} />
        </TooltipButton>
        <TooltipButton
          label={t("workshop.tip.redoKeyframe")}
          aria-label={`${t("workshop.redoKeyframe")} · ${label}`}
          disabled={busy || !canRegenerate}
          onClick={onRegenerate}
        >
          <CanvasIcon name="rotate" size={14} />
        </TooltipButton>
      </div>
      {preview && <WorkshopThumbPreview src={preview.src} alt={label} anchor={preview.anchor} />}
    </div>
  );
}
