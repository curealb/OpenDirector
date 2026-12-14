import { useState } from "react";
import type { VideoReferenceUrl } from "../../contracts/generated.ts";
import { useT } from "../../i18n/I18nProvider.tsx";

const limits = { image: 10, video: 5, audio: 5 } as const;
const kinds = ["image", "video", "audio"] as const;

export function MagiReferenceLinks({
  links,
  disabled,
  onChange,
}: {
  links: readonly VideoReferenceUrl[];
  disabled: boolean;
  onChange: (links: readonly VideoReferenceUrl[]) => void;
}) {
  const t = useT();
  const [kind, setKind] = useState<VideoReferenceUrl["kind"]>("image");
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const add = () => {
    const url = draft.trim();
    const parsed = URL.canParse(url) ? new URL(url) : undefined;
    if (!url.startsWith("https://") || !parsed?.hostname ||
        parsed.username || parsed.password || parsed.hash || /[\s\\]/u.test(url)) {
      setError(t("generation.magiLinks.invalid"));
      return;
    }
    if (links.filter((link) => link.kind === kind).length >= limits[kind]) {
      setError(t("generation.magiLinks.limit", { count: limits[kind] }));
      return;
    }
    onChange([...links, { kind, url }]);
    setDraft("");
    setError("");
  };
  return (
    <fieldset className="cw-magi-links nodrag nowheel" disabled={disabled}>
      <legend>{t("generation.magiLinks.label")}</legend>
      {links.length > 0 && (
        <ol>
          {links.map((link, index) => (
            <li key={index}>
              <span>{t(`generation.magiLinks.${link.kind}`)}</span>
              <span className="cw-magi-link-url" title={link.url}>{link.url}</span>
              <button
                type="button"
                aria-label={t("generation.magiLinks.remove", { index: index + 1 })}
                onClick={() => onChange(links.filter((_, i) => i !== index))}
              >×</button>
            </li>
          ))}
        </ol>
      )}
      <div className="cw-magi-link-row">
        <select aria-label={t("generation.magiLinks.kind")} value={kind} onChange={(event) => {
          setKind(event.target.value as VideoReferenceUrl["kind"]);
          setError("");
        }}>
          {kinds.map((item) => <option key={item} value={item}>{t(`generation.magiLinks.${item}`)}</option>)}
        </select>
        <input
          type="url"
          aria-label={t("generation.magiLinks.url")}
          placeholder={t("generation.magiLinks.url")}
          maxLength={4096}
          spellCheck={false}
          value={draft}
          onChange={(event) => { setDraft(event.target.value); setError(""); }}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
            event.preventDefault();
            event.stopPropagation();
            if (draft.trim()) add();
          }}
        />
        <button type="button" disabled={!draft.trim()} onClick={add}>{t("generation.magiLinks.add")}</button>
      </div>
      {error && <p role="alert">{error}</p>}
    </fieldset>
  );
}
