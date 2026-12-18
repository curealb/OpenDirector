import { createPortal } from "react-dom";
import type { ReactNode } from "react";
import { EditorModal } from "../media-tools/EditorModal";

export function WorkshopTextDialog({
  title,
  value,
  onChange,
  onClose,
  readOnly = false,
  toolbar,
  disabled = false,
  maxLength,
  placeholder,
}: {
  title: string;
  value: string;
  onChange?: (text: string) => void;
  onClose: () => void;
  readOnly?: boolean;
  toolbar?: ReactNode;
  disabled?: boolean;
  maxLength?: number;
  placeholder?: string;
}) {
  return createPortal(
    <EditorModal
      title={title}
      subtitle=""
      onClose={onClose}
      hideFooter
      className="cw-ws-text-dialog cw-editing-theme"
    >
      {toolbar && <div className="cw-ws-dialog-tools">{toolbar}</div>}
      <textarea
        autoFocus
        aria-label={title}
        readOnly={readOnly}
        disabled={disabled}
        maxLength={maxLength}
        placeholder={placeholder}
        value={value}
        onChange={(e) => onChange?.(e.target.value)}
      />
    </EditorModal>,
    document.body,
  );
}
