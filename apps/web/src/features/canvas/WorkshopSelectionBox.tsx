import {
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
} from "react";
import type { WorkshopCharacter } from "../../contracts/generated";
import { useT } from "../../i18n/I18nProvider";
import { CanvasIcon } from "./CanvasIcon";

export type WorkshopBox = {
  x: number;
  y: number;
  width: number;
  height: number;
};

const HANDLES = ["nw", "n", "ne", "e", "se", "s", "sw", "w"] as const;
type Handle = (typeof HANDLES)[number];
const MIN_SIZE = 0.02;
const clamp = (value: number, min: number, max: number) =>
  Math.min(Math.max(value, min), max);

function resizedBox(
  box: WorkshopBox,
  handle: Handle,
  dx: number,
  dy: number,
): WorkshopBox {
  let { x, y, width, height } = box;
  if (handle.includes("e")) width = clamp(width + dx, MIN_SIZE, 1 - x);
  if (handle.includes("s")) height = clamp(height + dy, MIN_SIZE, 1 - y);
  if (handle.includes("w")) {
    const left = clamp(x + dx, 0, x + width - MIN_SIZE);
    width += x - left;
    x = left;
  }
  if (handle.includes("n")) {
    const top = clamp(y + dy, 0, y + height - MIN_SIZE);
    height += y - top;
    y = top;
  }
  return { x, y, width, height };
}

export function WorkshopSelectionBox({
  box,
  bounds,
  characters,
  characterId = "",
  label,
  name,
  color,
  disabled,
  assigning,
  raised,
  onRaise,
  onAssign,
  onName,
  onResize,
  onClose,
}: {
  box: WorkshopBox;
  bounds: { left: number; top: number; width: number; height: number };
  characters: readonly WorkshopCharacter[];
  characterId?: string;
  label?: string;
  name: string;
  color: string;
  disabled: boolean;
  assigning: boolean;
  raised: boolean;
  onRaise: () => void;
  onAssign: (id: string) => void;
  onName: (name: string) => void;
  onResize?: (box: WorkshopBox) => void;
  onClose: () => void;
}) {
  const t = useT();
  const [draft, setDraft] = useState<WorkshopBox>();
  const [nameDraft, setNameDraft] = useState<string>();
  const drag = useRef<
    | {
        handle: Handle;
        box: WorkshopBox;
        width: number;
        height: number;
        pointerX: number;
        pointerY: number;
      }
    | undefined
  >(undefined);
  const shown = draft ?? box;
  const toolbarWidth = 212;
  const left = bounds.left + shown.x * bounds.width;
  const offset = Math.max(
    -left,
    Math.min(0, bounds.left * 2 + bounds.width - left - toolbarWidth),
  );
  const startResize =
    (handle: Handle) => (event: ReactPointerEvent<HTMLSpanElement>) => {
      if (disabled || !onResize || event.button !== 0) return;
      const surface = event.currentTarget.closest(".cw-ws-boxes");
      const rect = surface?.getBoundingClientRect();
      if (!rect?.width || !rect.height) return;
      event.preventDefault();
      event.stopPropagation();
      event.currentTarget.setPointerCapture(event.pointerId);
      drag.current = {
        handle,
        box,
        width: rect.width,
        height: rect.height,
        pointerX: event.clientX,
        pointerY: event.clientY,
      };
      setDraft(box);
    };
  const moveResize = (event: ReactPointerEvent<HTMLSpanElement>) => {
    const state = drag.current;
    if (!state) return;
    event.preventDefault();
    event.stopPropagation();
    setDraft(
      resizedBox(
        state.box,
        state.handle,
        (event.clientX - state.pointerX) / state.width,
        (event.clientY - state.pointerY) / state.height,
      ),
    );
  };
  const endResize = (event: ReactPointerEvent<HTMLSpanElement>) => {
    const state = drag.current;
    drag.current = undefined;
    const next = draft;
    setDraft(undefined);
    if (!state || !next) return;
    event.preventDefault();
    event.stopPropagation();
    if (
      next.x !== state.box.x ||
      next.y !== state.box.y ||
      next.width !== state.box.width ||
      next.height !== state.box.height
    )
      onResize?.(next);
  };
  return (
    <div
      className={`cw-ws-box${characterId ? "" : " is-unbound"}${raised ? " is-raised" : ""}`}
      data-binding={label ?? "pending"}
      style={
        {
          "--cw-ws-box-color": color,
          left: `${shown.x * 100}%`,
          top: `${shown.y * 100}%`,
          width: `${shown.width * 100}%`,
          height: `${shown.height * 100}%`,
        } as CSSProperties
      }
      onPointerDownCapture={(event) => {
        if (!disabled && event.button === 0) onRaise();
      }}
      onFocus={onRaise}
      onDragOver={(e) => {
        if (!e.dataTransfer.types.includes("application/opendirector-character")) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = disabled ? "none" : "copy";
      }}
      onDrop={(e) => {
        e.preventDefault();
        e.stopPropagation();
        const id = e.dataTransfer.getData("application/opendirector-character");
        if (!disabled && characters.some((c) => c.id === id)) onAssign(id);
      }}
    >
      {onResize &&
        !disabled &&
        HANDLES.map((handle) => (
          <span
            key={handle}
            className="cw-ws-box-handle"
            data-handle={handle}
            aria-hidden="true"
            onPointerDown={startResize(handle)}
            onPointerMove={moveResize}
            onPointerUp={endResize}
            onPointerCancel={endResize}
          />
        ))}
      {assigning && (
        <div
          className="cw-ws-box-progress"
          role="status"
          aria-label={t("workshop.savingBinding")}
        >
          <span className="cw-ws-tick-spinner" aria-hidden="true" />
        </div>
      )}
      <div
        className={`cw-ws-box-toolbar${bounds.top + shown.y * bounds.height < 33 ? " is-inside" : ""}`}
        aria-busy={assigning || undefined}
        style={{ width: toolbarWidth, left: offset }}
      >
        <input
          aria-label={t("workshop.selectionName")}
          title={name + " · " + t("workshop.selectionNameHint")}
          type="text"
          maxLength={64}
          value={nameDraft ?? name}
          disabled={disabled}
          onChange={(event) => setNameDraft(event.target.value)}
          onBlur={() => {
            if (nameDraft !== undefined && nameDraft.trim() !== name)
              onName(nameDraft.trim());
            setNameDraft(undefined);
          }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return;
            if (event.key === "Enter") {
              event.preventDefault();
              event.stopPropagation();
              event.currentTarget.blur();
            }
            if (event.key === "Escape") {
              event.preventDefault();
              event.stopPropagation();
              setNameDraft(undefined);
            }
          }}
        />
        <span className="cw-ws-box-arrow" aria-hidden="true">
          <CanvasIcon name="arrowRight" size={12} />
        </span>
        <select
          aria-label={t("workshop.boxMaterial", { label: name })}
          value={assigning ? "" : characterId}
          disabled={disabled}
          onChange={(e) => {
            if (e.target.value) onAssign(e.target.value);
          }}
        >
          <option value="" disabled>
            {t(assigning ? "workshop.bindingInProgress" : "workshop.selectReplacement")}
          </option>
          {characters.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
        <button
          aria-label={t("workshop.closeBox", { label: name })}
          title={t("workshop.closeBox", { label: name })}
          disabled={disabled}
          onClick={onClose}
        >
          <CanvasIcon name="close" size={13} />
        </button>
      </div>
    </div>
  );
}
