import { useState, type KeyboardEvent } from "react";
import { useT } from "../../i18n/I18nProvider";
import { CanvasIcon } from "./CanvasIcon";
import { CANVAS_CREATION_TOOLS } from "../media-tools/creationTools";
import type { CanvasNodeKind } from "../providers/model";
import { shortcutAriaKeys, shortcutKeys } from "./shortcuts";
import { TooltipButton } from "./TooltipButton";

const nodeTools = CANVAS_CREATION_TOOLS.filter((tool) => !tool.unavailable);

export function CanvasToolRail({
  readOnly,
  libraryOpen,
  onCreate,
  onAssets,
  onUpload,
}: {
  readOnly: boolean;
  libraryOpen: boolean;
  onCreate: (kind: CanvasNodeKind) => void;
  onAssets: () => void;
  onUpload: () => void;
}) {
  const t = useT();
  const [tabStop, setTabStop] = useState(0);
  const navigate = (event: KeyboardEvent<HTMLElement>) => {
    const buttons = Array.from(
      event.currentTarget.querySelectorAll<HTMLButtonElement>("button:enabled"),
    );
    const index = buttons.indexOf(event.target as HTMLButtonElement);
    let next: number;
    switch (event.key) {
      case "Home":
        next = 0;
        break;
      case "End":
        next = buttons.length - 1;
        break;
      case "ArrowDown":
        next = (index + 1) % buttons.length;
        break;
      case "ArrowUp":
        next = (index - 1 + buttons.length) % buttons.length;
        break;
      default:
        return;
    }
    event.preventDefault();
    event.stopPropagation();
    buttons[next].focus();
  };
  return (
    <div
      className="cw-rail"
      role="toolbar"
      aria-label={t("canvas.rail.tools")}
      aria-orientation="vertical"
      onKeyDown={navigate}
    >
      {nodeTools.map((tool, index) => (
        <TooltipButton
          key={tool.kind}
          data-node-kind={tool.kind}
          className="cw-rail-button"
          label={t("canvas.rail.add", { label: t(tool.labelKey) })}
          tooltipSide="right"
          shortcut={tool.kind === "text" ? shortcutKeys("add-text") : undefined}
          aria-keyshortcuts={
            tool.kind === "text" ? shortcutAriaKeys("add-text") : undefined
          }
          tabIndex={tabStop === index ? 0 : -1}
          disabled={readOnly}
          onFocus={() => setTabStop(index)}
          onClick={() => onCreate(tool.kind)}
        >
          <CanvasIcon name={tool.icon} size={18} />
          <span className="cw-rail-label">{t(tool.railLabelKey ?? tool.labelKey)}</span>
        </TooltipButton>
      ))}
      <span className="cw-divider" aria-hidden="true" />
      <button
        type="button"
        className="cw-rail-button"
        aria-haspopup="dialog"
        aria-expanded={libraryOpen}
        tabIndex={readOnly || tabStop === nodeTools.length ? 0 : -1}
        onFocus={() => setTabStop(nodeTools.length)}
        onClick={onAssets}
      >
        <CanvasIcon name="rail-folder" size={18} />
        <span className="cw-rail-label">{t("canvas.rail.assets")}</span>
      </button>
      <button
        type="button"
        className="cw-rail-button"
        aria-label={t("canvas.rail.uploadLocal")}
        aria-keyshortcuts={shortcutAriaKeys("upload")}
        disabled={readOnly}
        tabIndex={tabStop === nodeTools.length + 1 ? 0 : -1}
        onFocus={() => setTabStop(nodeTools.length + 1)}
        onClick={onUpload}
      >
        <CanvasIcon name="rail-upload" size={18} />
        <span className="cw-rail-label">{t("canvas.rail.upload")}</span>
      </button>
    </div>
  );
}
