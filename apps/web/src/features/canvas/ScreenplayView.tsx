import { memo, useMemo, useRef, useState } from "react";
import { useI18n, useT } from "../../i18n/I18nProvider";
import { formatList } from "../../i18n/format";
import { CanvasIcon } from "./CanvasIcon";
import { parseScreenplay, type Screenplay } from "./screenplay";
import { TextMarkdown } from "./TextMarkdown";
import "./screenplay.css";

function Summary({ script }: { script: Screenplay }) {
  const t = useT();
  return (
    <div className="cw-script-summary">
      <span>{t("script.scenes", { count: script.scenes.length })}</span>
      <span>{t("script.cast", { count: script.cast.size })}</span>
      <span>{t("script.lines", { count: script.dialogueCount })}</span>
      {script.seconds > 0 && (
        <span title={t("script.estimate")}>
          {t("script.time", { seconds: Math.ceil(script.seconds) })}
        </span>
      )}
    </div>
  );
}

export const TextCardBody = memo(function TextCardBody({
  text,
}: {
  text: string;
}) {
  const t = useT();
  const script = useMemo(() => parseScreenplay(text), [text]);
  if (!script?.scenes.length) return <TextMarkdown text={text} />;
  return (
    <div className="cw-script-card">
      <strong>
        <CanvasIcon name="clapperboard" size={15} />
        {t("script.mode")}
      </strong>
      <Summary script={script} />
      <TextMarkdown text={text} />
    </div>
  );
});

export function ScreenplayView({
  script,
  locked,
  onEdit,
  onAdd,
  onAssistant,
}: {
  script: Screenplay;
  locked: boolean;
  onEdit: (start: number, end: number) => void;
  onAdd: () => void;
  onAssistant?: () => void;
}) {
  const { t, locale } = useI18n();
  const body = useRef<HTMLDivElement>(null);
  const [active, setActive] = useState(0);
  const [character, setCharacter] = useState<string | null>(null);
  const scenes =
    character === null
      ? script.scenes
      : script.scenes.filter(
          (scene) =>
            scene.cast.includes(character) || scene.speakers.has(character),
        );
  const preface = character === null ? script.preface.trim() : "";
  const jump = (index: number) => {
    const target = body.current?.children.item(index + 1);
    target?.scrollIntoView({ block: "start" });
    setActive(index);
  };
  const actions = (
    <div className="cw-script-actions">
      {!locked && (
        <button type="button" onClick={onAdd}>
          <CanvasIcon name="plus" size={14} />
          {t("script.add")}
        </button>
      )}
      {onAssistant && (
        <button
          type="button"
          onClick={onAssistant}
          title={t("script.assistantHint")}
        >
          <CanvasIcon name="clapperboard" size={14} />
          {t("script.assistant")}
        </button>
      )}
    </div>
  );
  if (!script.scenes.length)
    return (
      <div className="cw-script-empty">
        <div>
          <h2>{t("script.empty")}</h2>
          {!locked && <p>{t("script.help")}</p>}
          <pre>{t("script.example", { number: 1 })}</pre>
          {actions}
        </div>
      </div>
    );
  return (
    <div className="cw-script">
      <aside>
        <h3>{t("script.outline")}</h3>
        <Summary script={script} />
        <nav aria-label={t("script.outline")}>
          {preface && (
            <button
              type="button"
              onClick={() => jump(-1)}
              aria-current={active === -1}
            >
              {t("script.notes")}
            </button>
          )}
          {scenes.map((scene, index) => (
            <button
              type="button"
              key={scene.start}
              onClick={() => jump(index)}
              aria-current={index === active}
            >
              {scene.heading}
            </button>
          ))}
        </nav>
        {script.cast.size > 0 && (
          <div className="cw-script-roster">
            <h3>{t("script.characters")}</h3>
            <div>
              {Array.from(script.cast, (name) => (
                <button
                  type="button"
                  key={name}
                  aria-pressed={name === character}
                  onClick={() => {
                    setCharacter(character === name ? null : name);
                    setActive(0);
                    body.current?.scrollTo(0, 0);
                  }}
                >
                  {name}
                </button>
              ))}
            </div>
            {character && (
              <div role="status">
                {t("script.scenes", { count: scenes.length })} ·{" "}
                {t("script.lines", {
                  count: scenes.reduce(
                    (sum, scene) => sum + (scene.speakers.get(character) ?? 0),
                    0,
                  ),
                })}
              </div>
            )}
          </div>
        )}
        {actions}
      </aside>
      <div className="cw-script-pages nowheel" tabIndex={0} ref={body}>
        <div>{preface && <TextMarkdown text={script.preface} />}</div>
        {scenes.map((scene) => {
          const names = new Set(scene.cast);
          const missing = [...scene.speakers.keys()].filter(
            (name) => !names.has(name),
          );
          return (
            <section key={scene.start}>
              <header>
                <h2>{scene.heading}</h2>
                {!locked && (
                  <button
                    type="button"
                    onClick={() => onEdit(scene.start, scene.end)}
                  >
                    {t("script.edit")}
                  </button>
                )}
              </header>
              <div className="cw-script-meta">
                {scene.cast.length > 0 && (
                  <span>{formatList(locale, scene.cast)}</span>
                )}
                {scene.seconds > 0 && (
                  <span title={t("script.estimate")}>
                    {t("script.time", { seconds: Math.ceil(scene.seconds) })}
                  </span>
                )}
              </div>
              {!scene.cast.length ? (
                <small>{t("script.noCast")}</small>
              ) : (
                missing.length > 0 && (
                  <small>
                    {t("script.missing", {
                      names: formatList(locale, missing),
                    })}
                  </small>
                )
              )}
              {scene.lines.map((line, index) => (
                <p
                  key={index}
                  className={`cw-script-${line.kind}`}
                  data-highlight={
                    (line.kind === "dialogue" && line.name === character) ||
                    undefined
                  }
                >
                  {line.kind === "dialogue" && (
                    <strong>
                      {line.name}
                      <em>{line.delivery}</em>
                    </strong>
                  )}
                  {line.text}
                </p>
              ))}
            </section>
          );
        })}
      </div>
    </div>
  );
}
