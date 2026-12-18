import { CanvasIcon } from "../canvas/CanvasIcon.tsx";
import {
  type ReactNode,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useDeploymentLogs, type Stage } from "../../backend/deploymentLogs.ts";
import {
  deploymentBusy,
  type LocalDeployment,
  type LocalModelsSnapshot,
} from "../../backend/localModels.ts";
import { useI18n } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import "./deployment-logs.css";

type Props = {
  wizard?: boolean;
  recipe: string;
  engine: string;
  deployment?: LocalDeployment;
  device: LocalModelsSnapshot["device"];
};

function hint(text: string): MessageKey | undefined {
  if (/no module named ['"]?uv\b/i.test(text)) return "localLogs.uv";
  if (/no module named/i.test(text)) return "localLogs.module";
  if (/out of memory|memoryerror|cannot allocate memory/i.test(text))
    return "localLogs.memory";
  if (/no space left|disk full/i.test(text)) return "localModels.error.disk";
  if (
    /connection (refused|reset)|timed? ?out|network is unreachable|failed to connect/i.test(
      text,
    )
  )
    return "localLogs.network";
  if (/permission denied|access denied|403 forbidden/i.test(text))
    return "localLogs.access";
  if (/address already in use/i.test(text)) return "localLogs.port";
}

function highlighted(text: string, query: string) {
  if (!query) return text;
  const escaped = query.replace(/[.*+?^$()|[\]\\{}]/g, "\\$&");
  return text
    .split(new RegExp("(" + escaped + ")", "ig"))
    .map((piece, i) => (i % 2 ? <mark key={i}>{piece}</mark> : piece));
}

export function DeploymentLogs(props: Props) {
  const { t } = useI18n();
  const state = props.deployment?.state;
  const [open, setOpen] = useState(state === "failed");
  const previous = useRef(state);
  useEffect(() => {
    if (state === "failed") setOpen(true);
    if (
      state === "ready" &&
      previous.current &&
      deploymentBusy(previous.current)
    )
      setOpen(false);
    previous.current = state;
  }, [state]);
  const title = !props.wizard
    ? "localModels.logs"
    : state === "failed"
      ? "localLogs.technicalDetails"
      : state === "running" || state === "ready" || state === "stopped"
        ? "localLogs.serviceDetails"
        : "localLogs.installDetails";
  const toggle = (
    <button
      className="od-logs-toggle"
      aria-expanded={open}
      onClick={() => setOpen(!open)}
    >
      <CanvasIcon name={open ? "chevronDown" : "chevronRight"} size={15} />
      {t(title)}
    </button>
  );
  return (
    <section className="od-logs">
      {open ? (
        <LogView {...props} toggle={toggle} key={props.recipe} />
      ) : (
        toggle
      )}
    </section>
  );
}

function LogView({
  recipe,
  engine,
  deployment,
  device,
  toggle,
}: Props & { toggle: ReactNode }) {
  const { t, locale } = useI18n();
  const [attempt, setAttempt] = useState("");
  const [stage, setStage] = useState("");
  const [level, setLevel] = useState("");
  const [search, setSearch] = useState("");
  const [searching, setSearching] = useState(false);
  const [large, setLarge] = useState(false);
  const [follow, setFollow] = useState(true);
  const [notice, setNotice] = useState<MessageKey>();
  const viewport = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const seen = useRef(0);
  const [pending, setPending] = useState(0);
  const state = deployment?.state;
  const running =
    !!state &&
    (deploymentBusy(state) || state === "ready" || state === "running");
  const data = useDeploymentLogs(recipe, attempt, running && !attempt, state);
  const selected = data?.options.find((o) => o.id === data.selected);
  const legacy = selected && !selected.started;
  const parts = data?.parts ?? [];
  const query = search.trim().toLowerCase();
  const rows = parts.flatMap((p) =>
    p.rows.map(([severity, text]) => ({ phase: p.phase, severity, text })),
  );
  const visible = rows.filter(
    (r) =>
      (!stage || stage === r.phase) &&
      (!level || level === r.severity) &&
      (!query || r.text.toLowerCase().includes(query)),
  );
  const failed = !!selected?.error || (!attempt && state === "failed");
  const diagnosis =
    (failed || legacy) &&
    [...rows]
      .reverse()
      .map((r) => hint(r.text))
      .find(Boolean);
  const last = Math.max(0, ...parts.map((p) => p.modified || 0));
  const label = (phase: Stage) => t(("localLogs." + phase) as MessageKey);
  const date = (n: number) => new Date(n).toLocaleString(locale);
  const plain = visible
    .map((r) => "[" + label(r.phase) + "] " + r.text)
    .join("\n");
  const report = [
    recipe,
    engine,
    t("localLogs.device") +
      " · " +
      [
        device.platform,
        device.arch,
        device.gpuName,
        device.memoryBytes &&
          Math.round(device.memoryBytes / 1024 ** 3) + " GiB",
      ]
        .filter(Boolean)
        .join(" · "),
    selected?.started && date(selected.started),
    selected?.id,
    ...parts
      .filter((p) => p.time)
      .map((p) => date(p.time!) + " · " + label(p.phase)),
    selected?.error || (!attempt && deployment?.errorCode),
    diagnosis && t(diagnosis),
    ...rows.slice(-80).map((r) => "[" + label(r.phase) + "] " + r.text),
  ]
    .filter(Boolean)
    .join("\n");
  const boundary = parts.reduce((n, p) => n + p.cursor, 0);
  function jump() {
    const box = viewport.current;
    const line = box
      ?.querySelectorAll<HTMLElement>('[data-level="error"]')
      .item(visible.filter((r) => r.severity === "error").length - 1);
    if (box && line) box.scrollTop = line.offsetTop - box.clientHeight / 2;
  }
  useEffect(() => {
    if (state === "preparing" || state === "failed") {
      setAttempt("");
      setStage("");
      setLevel("");
      setSearch("");
      setFollow(true);
    }
  }, [state]);
  useLayoutEffect(() => {
    const box = viewport.current;
    if (!box || !data) return;
    if (follow) {
      box.scrollTop = box.scrollHeight;
      if (failed) jump();
      seen.current = rows.length;
      setPending(0);
    } else setPending(Math.max(0, rows.length - seen.current));
  }, [boundary, follow, failed, large, stage, level, query, data?.selected]);
  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => setNotice(undefined), 2500);
    return () => clearTimeout(timer);
  }, [notice]);
  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setNotice("localLogs.copied");
    } catch {
      setNotice("localLogs.denied");
    }
  }
  function save() {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(
      new Blob([plain], { type: "text/plain;charset=utf-8" }),
    );
    a.download = recipe + "-" + data?.selected + ".log";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  function toggleSearch(next: boolean) {
    setSearching(next);
    if (!next) setSearch("");
    else requestAnimationFrame(() => input.current?.focus());
  }
  function resize() {
    if (large) {
      setAttempt("");
      setStage("");
      setLevel("");
      setFollow(true);
    }
    setLarge(!large);
  }
  const expandLabel = t(large ? "localLogs.shrink" : "localLogs.expand");
  return (
    <div
      className="od-log-view"
      data-large={large}
      onKeyDown={(e) => {
        if ((e.metaKey || e.ctrlKey) && e.key === "f") {
          e.preventDefault();
          e.stopPropagation();
          toggleSearch(true);
        }
        if (e.key === "Escape" && (large || searching)) {
          e.stopPropagation();
          e.preventDefault();
          if (searching) toggleSearch(false);
          else resize();
        }
      }}
    >
      <header>
        {toggle}
        {notice && <span role="status">{t(notice)}</span>}
        <button
          title={t("localLogs.search")}
          aria-label={t("localLogs.search")}
          aria-pressed={searching}
          onClick={() => toggleSearch(!searching)}
        >
          <CanvasIcon name="search" size={16} />
        </button>
        <button
          title={t("localLogs.copy")}
          aria-label={t("localLogs.copy")}
          disabled={!plain}
          onClick={() => void copy(plain)}
        >
          <CanvasIcon name="copy" size={16} />
        </button>
        <button title={expandLabel} aria-label={expandLabel} onClick={resize}>
          <CanvasIcon name={large ? "collapse" : "expand"} size={16} />
        </button>
        {large && (
          <div className="od-log-tools">
            <select
              aria-label={t("localLogs.attempt")}
              value={attempt}
              onChange={(e) => {
                setAttempt(e.target.value);
                setStage("");
                setFollow(true);
                setSearch("");
                setLevel("");
              }}
            >
              <option value="">
                {t(
                  data?.options[0]?.id === "shared"
                    ? "localLogs.shared"
                    : data?.options[0]?.id === "model"
                      ? "localLogs.model"
                      : "localLogs.recent",
                )}
              </option>
              {data?.options.slice(1).map((o) => (
                <option key={o.id} value={o.id}>
                  {o.started
                    ? date(o.started) +
                      " · " +
                      (o.error
                        ? t("localLogs.failed")
                        : o.finished
                          ? t("localLogs.ended")
                          : t("localLogs.recent"))
                    : t(
                        o.id === "shared"
                          ? "localLogs.shared"
                          : "localLogs.model",
                      )}
                </option>
              ))}
            </select>
            <select
              aria-label={t("localLogs.stage")}
              value={stage}
              onChange={(e) => setStage(e.target.value)}
            >
              <option value="">
                {t("localLogs.stage")} · {t("localModels.all")}
              </option>
              {parts.map((p) => (
                <option key={p.phase} value={p.phase}>
                  {label(p.phase)}
                </option>
              ))}
            </select>
            <select
              aria-label={t("localLogs.level")}
              value={level}
              onChange={(e) => setLevel(e.target.value)}
            >
              <option value="">
                {t("localLogs.level")} · {t("localModels.all")}
              </option>
              <option value="error">{t("localLogs.error")}</option>
              <option value="warn">{t("localLogs.warn")}</option>
            </select>
          </div>
        )}
      </header>
      {legacy && <div className="od-log-note">{t("localLogs.legacy")}</div>}
      {failed && (
        <div className="od-log-hint">
          {diagnosis && <span>{t(diagnosis)}</span>}
          <button onClick={() => void copy(report)}>
            {t("localLogs.report")}
          </button>
        </div>
      )}
      {searching && (
        <input
          ref={input}
          type="search"
          maxLength={120}
          value={search}
          placeholder={t("localLogs.search")}
          aria-label={t("localLogs.search")}
          onChange={(e) => setSearch(e.target.value)}
        />
      )}
      <div className="od-log-body">
        <div
          className="od-log-screen"
          ref={viewport}
          tabIndex={0}
          onScroll={(e) => {
            const box = e.currentTarget;
            if (
              follow &&
              box.scrollTop + box.clientHeight < box.scrollHeight - 6
            ) {
              seen.current = rows.length;
              setFollow(false);
            } else if (
              !follow &&
              box.scrollTop + box.clientHeight >= box.scrollHeight - 6
            )
              setFollow(true);
          }}
        >
          {!data || data.unavailable || !visible.length ? (
            <div className="od-log-empty">
              {t(
                !data
                  ? "localLogs.loading"
                  : data.unavailable
                    ? "localLogs.unavailable"
                    : rows.length
                      ? "localLogs.noMatches"
                      : "localLogs.empty",
              )}
            </div>
          ) : (
            visible.map((r, i) => (
              <div key={i} data-level={r.severity}>
                {large && visible[i - 1]?.phase !== r.phase && (
                  <b>
                    {label(r.phase)} ·{" "}
                    {parts.find((p) => p.phase === r.phase)?.file}
                  </b>
                )}
                <div className="od-log-row">
                  {large && <span>{i + 1}</span>}
                  <span className="od-log-text">
                    {highlighted(r.text, query)}
                  </span>
                </div>
              </div>
            ))
          )}
        </div>
        {!follow && running && !attempt && (
          <button className="od-log-resume" onClick={() => setFollow(true)}>
            {pending
              ? t("localLogs.new", { count: pending })
              : t("localLogs.latest")}{" "}
            ↓
          </button>
        )}
      </div>
      {large && (
        <>
          <footer>
            <span>{t("localLogs.lines", { count: visible.length })}</span>
            {!rows.length && parts.length > 0 && (
              <span>{parts.at(-1)?.file}</span>
            )}
            {!!last && <span>{t("localLogs.last", { time: date(last) })}</span>}
            {visible.some((r) => r.severity === "error") && (
              <button
                onClick={() => {
                  setFollow(false);
                  jump();
                }}
              >
                {t("localLogs.jump")}
              </button>
            )}

            {!failed && (
              <button onClick={() => void copy(report)}>
                {t("localLogs.report")}
              </button>
            )}
            <button disabled={!plain} onClick={save}>
              {t("localLogs.save")}
            </button>
          </footer>
          <div className="od-log-note">{t("localLogs.sanitized")}</div>
        </>
      )}
      {large && parts.some((p) => p.truncated) && (
        <div className="od-log-note">{t("localLogs.tail")}</div>
      )}
    </div>
  );
}
