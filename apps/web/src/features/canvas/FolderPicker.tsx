import { folderTitles } from "../../backend/folders";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { errorMessage, json, request } from "../../backend/api";
import type { FolderKey, Listing, Location } from "../../backend/folders";
import { useI18n } from "../../i18n/I18nProvider";
import { CanvasIcon } from "./CanvasIcon";

export function FolderPicker({ folderKey, busy, saveError, onSelect, onClose }: {
  folderKey: FolderKey;
  busy: boolean;
  saveError: string;
  onSelect: (path: string) => void;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const dialog = useRef<HTMLDialogElement>(null);
  const [listing, setListing] = useState<Listing>();
  const [query, setQuery] = useState<{ path?: string }>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("");
  const [places, setPlaces] = useState(false);
  const [hidden, setHidden] = useState(false);
  const [limit, setLimit] = useState(100);

  useLayoutEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    request<Listing>("/settings/folders/browse", {
      ...json("POST", { key: folderKey, ...query }),
      signal: controller.signal,
    }).then(result => {
      if (controller.signal.aborted) return;
      setListing(result);
      setPlaces(false);
      setFilter("");
      setLimit(100);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(errorMessage(reason));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [folderKey, query]);

  function name(item: Location) {
    if (item.kind === "home") return t("settings.folderHome");
    if (item.kind === "system") return t("settings.folderSystem");
    if (item.kind === "volumes") return t("settings.folderVolumes");
    return item.name || item.path;
  }

  const search = filter.trim().toLowerCase();
  const children = listing?.children.filter(item =>
    (hidden || !item.name.startsWith(".")) && item.name.toLowerCase().includes(search),
  ) ?? [];
  const disabled = loading || busy;
  const title = t(folderTitles[folderKey]);
  const placesLabel = t(listing?.places.some(item => item.kind === "drive")
    ? "settings.folderDrives"
    : "settings.folderPlaces");

  return (
    <dialog className="cw-folder-picker" ref={dialog} aria-labelledby="folder-picker-title"
      onCancel={event => {
        event.stopPropagation();
        event.preventDefault();
        if (!busy) onClose();
      }}
      onKeyDown={event => event.stopPropagation()}>
      <header>
        <h3 id="folder-picker-title">{title}</h3>
        <button className="cw-settings-button cw-settings-button-icon" disabled={busy}
          aria-label={t("common.close")} onClick={onClose}><CanvasIcon name="close" size={16} /></button>
      </header>
      <div className="cw-picker-locations">
        <button type="button" className="cw-settings-button cw-picker-locations-button"
          aria-pressed={places} disabled={disabled || !listing}
          title={placesLabel}
          onClick={() => {
            setPlaces(value => !value);
            setError("");
          }}>
          <CanvasIcon name="drive" size={16} />
          <span>{placesLabel}</span>
        </button>
      </div>
      {!places && <nav className="cw-picker-path" aria-label={t("settings.folderPath")}>
        <ol>
          {listing?.trail.map((item, index) => (
            <li key={item.path}>
              <CanvasIcon name="chevronRight" size={13} />
              {index === listing.trail.length - 1
                ? <span aria-current="location" title={item.path}>{name(item)}</span>
                : <button title={item.path} disabled={disabled} onClick={() => setQuery({ path: item.path })}>
                    {name(item)}
                  </button>}
            </li>
          ))}
        </ol>
      </nav>}
      {!places && <input type="search" aria-label={t("settings.folderFilter")} placeholder={t("settings.folderFilter")}
        value={filter} onChange={event => { setFilter(event.target.value); setLimit(100); }} />}
      <div className="cw-picker-list" key={places ? "places" : listing?.path} aria-busy={loading}>
        {loading ? <p role="status">{t("settings.folderLoading")}</p> : places ? listing?.places.map(item => (
          <button key={item.path} disabled={busy} title={item.path} onClick={() => setQuery({ path: item.path })}>
            <CanvasIcon name="folder" size={17} />
            <span>{name(item)}</span>
            <CanvasIcon name="chevronRight" size={14} />
          </button>
        )) : <>
          {children.slice(0, limit).map(item => (
            <button key={item.path} disabled={busy} onClick={() => setQuery({ path: item.path })}>
              <CanvasIcon name="folder" size={17} />
              <span>{item.name}</span>
              <CanvasIcon name="chevronRight" size={14} />
            </button>
          ))}
          {!children.length && !error && <p>{t(search ? "common.noMatches" : "settings.folderEmpty")}</p>}
          {children.length > limit &&
            <button onClick={() => setLimit(limit + 100)}>{t("common.more")}</button>}
        </>}
      </div>
      {(error || saveError) && <div role="alert">{error || saveError}</div>}
      <footer>
        {!places && <label><input type="checkbox" checked={hidden} onChange={event => setHidden(event.target.checked)} />
          {t("settings.folderHidden")}</label>}
        <button className="cw-settings-button" disabled={busy} onClick={onClose}>{t("common.cancel")}</button>
        {!places && <button className="cw-settings-button cw-settings-button-primary" disabled={disabled || !listing || !!error}
          onClick={() => listing && onSelect(listing.path)}>
          {t(busy ? "settings.switchingFolder" : "settings.folderSelect")}
        </button>}
      </footer>
    </dialog>
  );
}
