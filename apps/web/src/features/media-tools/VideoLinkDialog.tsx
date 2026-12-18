import { useEffect, useRef, useState } from "react";
import { errorMessage } from "../../backend/api";
import { useT } from "../../i18n/I18nProvider";

export function VideoLinkDialog({
  onClose,
  onSubmit,
}: {
  onClose: () => void;
  onSubmit: (url: string, signal: AbortSignal) => Promise<void>;
}) {
  const t = useT();
  const dialog = useRef<HTMLDialogElement>(null);
  const download = useRef<AbortController | null>(null);
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => {
      download.current?.abort();
      element.close();
    };
  }, []);
  const cancel = () => {
    download.current?.abort();
    onClose();
  };
  return (
    <dialog
      ref={dialog}
      className="cw-project-dialog"
      aria-labelledby="video-link-dialog-title"
      onCancel={(event) => {
        event.preventDefault();
        cancel();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) cancel();
      }}
    >
      <form
        onSubmit={async (event) => {
          event.preventDefault();
          if (busy || !url.trim()) return;
          const controller = new AbortController();
          download.current = controller;
          setBusy(true);
          setError("");
          try {
            await onSubmit(url.trim(), controller.signal);
            if (!controller.signal.aborted) onClose();
          } catch (reason) {
            if (!controller.signal.aborted) setError(errorMessage(reason));
          } finally {
            if (download.current === controller) download.current = null;
            if (!controller.signal.aborted) setBusy(false);
          }
        }}
      >
        <h2 id="video-link-dialog-title">{t("canvas.linkImport.title")}</h2>
        <label htmlFor="canvas-video-link">{t("canvas.linkImport.label")}</label>
        <input
          id="canvas-video-link"
          type="url"
          inputMode="url"
          autoFocus
          required
          maxLength={2048}
          disabled={busy}
          value={url}
          onChange={(event) => setUrl(event.target.value)}
          placeholder="https://"
        />
        <p>{busy ? t("canvas.linkImport.downloading") : t("canvas.linkImport.hint")}</p>
        {error && (
          <p className="cw-project-error" role="alert">
            {error}
          </p>
        )}
        <div className="cw-project-dialog-actions">
          <button type="button" onClick={cancel}>
            {t("common.cancel")}
          </button>
          <button
            className="cw-light-button"
            disabled={busy || !url.trim()}
            type="submit"
          >
            {busy ? t("canvas.linkImport.importing") : t("canvas.linkImport.submit")}
          </button>
        </div>
      </form>
    </dialog>
  );
}
