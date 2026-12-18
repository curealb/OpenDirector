import { useState } from "react";
import { useT } from "../../i18n/I18nProvider";
import { EditorModal } from "../media-tools/EditorModal";

export interface WorkshopKeyframeReuseOption {
  readonly runId: string;
  readonly assetId: string;
  readonly segmentIndex: number;
  readonly time: number;
}

export function WorkshopKeyframeReuseDialog({
  options,
  thumbnails,
  formatTime,
  onDone,
}: {
  options: readonly WorkshopKeyframeReuseOption[];
  thumbnails: Readonly<Record<string, string>>;
  formatTime: (time: number) => string;
  onDone: (selected?: string[]) => void;
}) {
  const t = useT();
  const [selected, setSelected] = useState<string[]>([]);
  const allSelected = selected.length === options.length;

  return (
    <EditorModal
      title={t("workshop.keyframeReuseTitle")}
      subtitle=""
      className="cw-character-workshop cw-ws-reuse-dialog"
      hideFooter
      onClose={() => onDone()}
    >
      <label className="cw-ws-reuse-all">
        <input
          type="checkbox"
          checked={allSelected}
          ref={(input) => {
            if (input)
              input.indeterminate = selected.length > 0 && !allSelected;
          }}
          onChange={() =>
            setSelected(allSelected ? [] : options.map(({ runId }) => runId))
          }
        />
        {t("workshop.keyframeReuseSelectAll")}
      </label>
      <div
        className={`cw-ws-reuse-grid${options.length === 1 ? " is-single" : ""}`}
      >
        {options.map(({ runId, assetId, segmentIndex, time }) => {
          const label = t("workshop.keyframeReuseAt", {
            index: segmentIndex,
            time: formatTime(time),
          });
          const checked = selected.includes(runId);
          return (
            <div className="cw-ws-reuse-card" key={runId}>
              {thumbnails[assetId] && (
                <img
                  src={thumbnails[assetId]}
                  alt={label}
                  draggable={false}
                />
              )}
              <span>{label}</span>
              <button
                type="button"
                role="checkbox"
                aria-checked={checked}
                aria-label={label}
                className={`cw-lib-check${checked ? " cw-lib-check-on" : ""}`}
                onClick={() =>
                  setSelected((current) =>
                    current.includes(runId)
                      ? current.filter((id) => id !== runId)
                      : [...current, runId],
                  )
                }
              />
            </div>
          );
        })}
      </div>
      <p className="cw-ws-reuse-hint">{t("workshop.keyframeReuseHint")}</p>
      <div className="cw-ws-reuse-actions">
        <button
          type="button"
          className="cw-domain-primary"
          onClick={() => onDone(selected)}
        >
          {t("common.confirm")}
        </button>
        <button type="button" onClick={() => onDone()}>
          {t("common.cancel")}
        </button>
      </div>
    </EditorModal>
  );
}
