import type { CanvasNode } from "../providers/model";
import { CanvasIcon } from "./CanvasIcon";
import { assetDisplayName } from "../library/assetNames";
import { useT } from "../../i18n/I18nProvider.tsx";
import { AssetMedia } from "../library/useAssetMedia.tsx";

/** Inserting a mention and removing its relation are separate sibling buttons. */
export function ReferenceThumbnail({
  node,
  media,
  title,
  disabled,
  removalDisabled,
  onInsert,
  onRemove,
}: ({ node: CanvasNode; media?: never } | {
  node?: never;
  media: { name: string; kind: string; imageSrc?: string };
}) & {
  title?: string;
  disabled: boolean;
  removalDisabled: boolean;
  onInsert: () => void;
  onRemove: () => void;
}) {
  const t = useT();
  const source = node ? {
    name: node.data.title,
    kind: node.type,
    imageSrc: node.data.assetState !== "missing" ? node.data.src : undefined,
  } : media;
  const name = assetDisplayName(source.name);
  return (
    <div className="cw-reference-thumbnail">
      <button
        type="button"
        className="cw-reference-chip"
        aria-label={t("canvasNodes.reference.aria", { name })}
        title={title ?? name}
        disabled={disabled}
        onMouseDown={(event) => event.preventDefault()}
        onClick={onInsert}
      >
        {source.kind === "image" && source.imageSrc ? (
          <AssetMedia as="img" src={source.imageSrc} alt="" draggable={false} />
        ) : (
          <CanvasIcon name={source.kind} size={22} />
        )}
        <span className="cw-reference-kind" aria-hidden>
          <CanvasIcon name={source.kind} size={10} />
        </span>
        <span>{name}</span>
      </button>
      <button
        type="button"
        className="cw-reference-remove"
        aria-label={t("canvasNodes.reference.remove", { name })}
        title={t("canvasNodes.reference.remove", { name })}
        disabled={removalDisabled}
        onMouseDown={(event) => event.preventDefault()}
        onClick={onRemove}
      >
        <CanvasIcon name="close" size={11} />
      </button>
    </div>
  );
}
