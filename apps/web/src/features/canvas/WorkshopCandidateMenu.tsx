import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { CanvasIcon } from "./CanvasIcon";
import { useT } from "../../i18n/I18nProvider";
import type { WorkshopRun } from "../../contracts/generated";

const IN_FLIGHT = ["queued", "analyzing", "generating", "restoring"];

export function WorkshopCandidateMenu({
  candidates,
  status,
  value,
  disabled = false,
  onSelect,
  onDelete,
}: {
  candidates: readonly WorkshopRun[];
  status: (run: WorkshopRun) => string;
  value: string;
  disabled?: boolean;
  onSelect: (id: string) => void;
  onDelete: (id: string) => void;
}) {
  const t = useT();
  const trigger = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const current = candidates.find((row) => row.id === value);
  const label = (row: WorkshopRun) => {
    const index = row.candidateNumber ?? candidates.indexOf(row) + 1;
    return `${t(row.combinedPreview ? "workshop.imageAndVideo" : row.kind === "frame" ? "workshop.frame" : "workshop.video")} ${index} · ${status(row)}`;
  };
  useLayoutEffect(() => {
    if (!open) return;
    const element = list.current;
    const anchor = trigger.current;
    if (!element || !anchor) return;
    const bounds = element.getBoundingClientRect();
    const box = anchor.getBoundingClientRect();
    const gap = 6;
    element.style.left = `${Math.round(
      Math.max(12, Math.min(box.right - bounds.width, window.innerWidth - bounds.width - 12)),
    )}px`;
    const below = box.bottom + gap;
    element.style.top = `${Math.round(
      below + bounds.height <= window.innerHeight - 12
        ? below
        : Math.max(12, box.top - bounds.height - gap),
    )}px`;
  }, [open, candidates.length]);
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      const target = event.target as Node;
      if (list.current?.contains(target) || trigger.current?.contains(target)) return;
      setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("pointerdown", close, true);
    window.addEventListener("keydown", escape, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("pointerdown", close, true);
      window.removeEventListener("keydown", escape, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);
  return (
    <>
      <button
        ref={trigger}
        type="button"
        className={`cw-ws-candidate-trigger${open ? " is-open" : ""}`}
        aria-label={t("workshop.candidates")}
        aria-expanded={open}
        aria-haspopup="listbox"
        disabled={disabled}
        onClick={() => setOpen((value) => !value)}
      >
        <span>{current ? label(current) : t("workshop.noCandidate")}</span>
        <CanvasIcon name="chevronDown" size={11} />
      </button>
      {open &&
        createPortal(
          <div
            ref={list}
            className="cw-ws-candidate-menu"
            role="listbox"
            aria-label={t("workshop.candidates")}
          >
            {candidates.map((row) => (
              <div
                key={row.id}
                className={`cw-ws-candidate-row${row.id === value ? " is-active" : ""}`}
              >
                <button
                  type="button"
                  role="option"
                  aria-selected={row.id === value}
                  onClick={() => {
                    onSelect(row.id);
                    setOpen(false);
                  }}
                >
                  {row.id === value ? (
                    <CanvasIcon name="check" size={11} />
                  ) : (
                    <span className="cw-ws-candidate-check-space" aria-hidden="true" />
                  )}
                  <span>{label(row)}</span>
                </button>
                {!IN_FLIGHT.includes(row.status) && (
                  <button
                    type="button"
                    className="cw-ws-candidate-delete"
                    aria-label={t("workshop.deleteCandidate")}
                    title={t("workshop.deleteCandidate")}
                    disabled={disabled}
                    onClick={(event) => {
                      event.stopPropagation();
                      onDelete(row.id);
                    }}
                  >
                    <CanvasIcon name="close" size={12} />
                  </button>
                )}
              </div>
            ))}
          </div>,
          document.body,
        )}
    </>
  );
}
