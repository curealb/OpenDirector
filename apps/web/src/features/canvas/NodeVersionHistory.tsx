import { useEffect, useRef, useState } from "react";
import type {
  Asset,
  CanvasItem,
  InputSnapshot,
  ObjectVersion,
  ProjectSnapshot,
  Point,
} from "../../contracts/generated.ts";
import {
  assetReference,
  creationClient,
  CreationCommandError,
  creationPath,
  objectVersion,
} from "../../backend/creationClient.ts";
import { errorMessage, request } from "../../backend/api.ts";
import { CanvasIcon } from "./CanvasIcon";
import { VideoVersionPreview } from "../media-tools/VideoVersionPreview";
import { NodeVersionComposer } from "./NodeVersionComposer";
import "./generation-composer.css";
import "./node-editors.css";
import "./node-version-history.css";
import { useI18n, useT } from "../../i18n/I18nProvider.tsx";
import { formatDateTime } from "../../i18n/format";
import {
  adoptableVersion,
  artifactDetailKey,
  artifactNote,
  artifactRoleKey,
  isSeparationTrack,
} from "./artifactLabel.ts";

export interface NodeVersion {
  asset: Asset;
  source: string;
  available: boolean;
  inputSnapshot: InputSnapshot | null;
  modelAvailable: boolean | null;
  currentReferencesDiffer: boolean;
  jobId: string | null;
  createdAt?: string | null;
  role?: string | null;
  variant?: string | null;
  track?: string | null;
  targetLanguage?: string | null;
}
interface VersionListing {
  item: CanvasItem;
  versions: NodeVersion[];
  artifacts: NodeVersion[];
  currentAssetId: string | null;
  blockingJobIds: string[];
  expectedVersions: ObjectVersion[];
  eventCursor: number;
}

async function readVersions(
  projectId: string,
  itemId: string,
  video: boolean,
  signal?: AbortSignal,
) {
  const value = await request<VersionListing>(
    `${creationPath(projectId)}/items/${itemId}/versions`,
    { signal },
  );
  const recordedTime = (version: NodeVersion) => {
    const time = Date.parse(version.createdAt ?? "");
    return Number.isFinite(time) ? time : Number.MIN_SAFE_INTEGER;
  };
  const versions = [...value.versions].sort(
    (a, b) => recordedTime(b) - recordedTime(a),
  );
  if (!video) {
    const current = versions.findIndex(
      (version) => version.asset.id === value.currentAssetId,
    );
    if (current > 0) versions.unshift(...versions.splice(current, 1));
  }
  return { ...value, versions };
}

/** One inventory request per content change, never per node or pointer movement. */
export function useNodeVersionCounts(projectId: string, enabled: boolean) {
  const [counts, setCounts] = useState<Record<string, number>>({});
  useEffect(() => {
    if (!enabled) return;
    const client = creationClient(projectId);
    let key = "",
      active = true,
      loaded = false,
      ticket = 0;
    let timer: ReturnType<typeof setTimeout>;
    const abort = new AbortController();
    setCounts({});
    const update = (snapshot: ProjectSnapshot) => {
      const next = JSON.stringify([
        snapshot.assets.map((asset) => asset.id),
        snapshot.results.map((result) => result.id),
        snapshot.generationSpecs.map((spec) => [spec.id, spec.currentResultId]),
        snapshot.canvasItems.map((item) => [item.id, item.binding]),
      ]);
      if (next === key) return;
      key = next;
      const sequence = ++ticket;
      clearTimeout(timer);
      timer = setTimeout(() => {
        void request<{ counts: Record<string, number> }>(
          `${creationPath(projectId)}/version-counts`,
          { signal: abort.signal },
        )
          .then((value) => {
            if (active && sequence === ticket) {
              loaded = true;
              setCounts(value.counts);
            }
          })
          .catch(() => {
            if (active && sequence === ticket) key = "";
          });
      }, loaded ? 180 : 1500);
    };
    const unsubscribe = client.listen(update);
    if (client.snapshot) update(client.snapshot);
    return () => {
      active = false;
      abort.abort();
      clearTimeout(timer);
      unsubscribe();
    };
  }, [projectId, enabled]);
  return counts;
}

export function VersionMedia({
  projectId,
  assetId,
  kind,
  name,
  compact = false,
}: {
  projectId: string;
  assetId: string;
  kind: string;
  name: string;
  compact?: boolean;
}) {
  const t = useT();
  const [content, setContent] = useState<string>();
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setContent(undefined);
    setError("");
    const client = creationClient(projectId);
    void (
      kind === "text"
        ? client.textContent(assetId)
        : kind === "image"
          ? client.thumbnailUrl(assetId)
          : client.mediaUrl(assetId)
    )
      .then((value) => {
        if (active) setContent(value);
      })
      .catch((reason) => {
        if (active) setError(errorMessage(reason));
      });
    return () => {
      active = false;
    };
  }, [projectId, assetId, kind]);
  return (
    <div className={`cw-version-media${compact ? " is-compact" : ""}`}>
      {error ? (
        <span role="status">
          {t("canvasNodes.version.missingMedia", { error })}
        </span>
      ) : content === undefined ? (
        <span>{t("canvasNodes.version.reading")}</span>
      ) : kind === "text" ? (
        <pre>{content || t("canvasNodes.version.emptyText")}</pre>
      ) : kind === "image" ? (
        <img src={content} alt={name} />
      ) : kind === "video" ? (
        <video src={content} controls preload="metadata" aria-label={name} />
      ) : kind === "audio" ? (
        <audio src={content} controls preload="metadata" aria-label={name} />
      ) : (
        <span>{name}</span>
      )}
    </div>
  );
}

function VersionDetails({
  projectId,
  version,
  isCurrent,
}: {
  projectId: string;
  version: NodeVersion;
  isCurrent: boolean;
}) {
  const { t, locale } = useI18n();
  const element = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  const created = Date.parse(version.createdAt ?? "");
  const time = Number.isFinite(created);
  useEffect(() => {
    // Keep the list geometry fixed without fetching every historical media file.
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        setVisible(true);
        observer.disconnect();
      }
    });
    if (element.current) observer.observe(element.current);
    const revealIfOnScreen = () => {
      const target = element.current;
      if (!target) return false;
      const rect = target.getBoundingClientRect();
      const list = target
        .closest(".cw-version-list")
        ?.getBoundingClientRect();
      const onScreen =
        rect.bottom > 0 &&
        rect.top < window.innerHeight &&
        rect.right > 0 &&
        rect.left < window.innerWidth &&
        (!list || (rect.bottom > list.top && rect.top < list.bottom));
      if (onScreen) setVisible(true);
      return onScreen || !list;
    };
    const list = element.current?.closest(".cw-version-list");
    const reveal = () => {
      if (!revealIfOnScreen()) return false;
      window.clearInterval(timer);
      list?.removeEventListener("scroll", reveal);
      return true;
    };
    const timer = window.setInterval(reveal, 250);
    list?.addEventListener("scroll", reveal, { passive: true });
    const stop = window.setTimeout(() => window.clearInterval(timer), 3000);
    return () => {
      observer.disconnect();
      window.clearInterval(timer);
      window.clearTimeout(stop);
      list?.removeEventListener("scroll", reveal);
    };
  }, []);
  return (
    <div ref={element} className="cw-version-details" aria-busy={!visible}>
      {visible && (
        <>
          {(isCurrent || time) && (
            <div className="cw-version-details-labels">
              {isCurrent && (
                <span className="cw-version-current">
                  {t("canvasNodes.version.current")}
                </span>
              )}
              {time && (
                <time
                  className="cw-version-time"
                  dateTime={version.createdAt ?? undefined}
                  title={t("canvasNodes.version.generationTime")}
                >
                  {formatDateTime(locale, created)}
                </time>
              )}
            </div>
          )}
          {version.available ? (
            <VersionMedia
              projectId={projectId}
              assetId={version.asset.id}
              kind={version.asset.kind}
              name={version.asset.name}
            />
          ) : (
            <p role="status">{t("canvasNodes.version.missingFile")}</p>
          )}
          <NodeVersionComposer projectId={projectId} version={version} />
        </>
      )}
    </div>
  );
}

function artifactFileHint(asset: Asset) {
  const ext = asset.name.split(".").pop()?.toLowerCase();
  const type =
    ext && ext !== asset.name.toLowerCase() && ext.length <= 5
      ? ext.toUpperCase()
      : asset.kind.toUpperCase();
  const kb = Math.ceil(asset.metadata.size / 1024);
  const size =
    kb >= 1024 ? `${(kb / 1024).toFixed(1)} MB` : `${Math.max(1, kb)} KB`;
  return `${type} · ${size}`;
}

function ArtifactDetails({
  projectId,
  version,
  defaultOpen = false,
}: {
  projectId: string;
  version: NodeVersion;
  defaultOpen?: boolean;
}) {
  const t = useT();
  const [open, setOpen] = useState(defaultOpen);
  const role = artifactDetailKey(version) ? null : artifactRoleKey(version);
  const note = artifactNote(version, t);
  return (
    <details
      className="cw-version-artifact-entry"
      data-artifact-role={version.role ?? "primary"}
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary title={version.asset.name}>
        <span>
          {[role ? t(role) : "", note].filter(Boolean).join(" · ") ||
            version.asset.name}
        </span>
        <small>{artifactFileHint(version.asset)}</small>
      </summary>
      {open &&
        (version.available ? (
          <VersionMedia
            projectId={projectId}
            assetId={version.asset.id}
            kind={version.asset.kind}
            name={version.asset.name}
          />
        ) : (
          <p role="status">{t("canvasNodes.version.missingFile")}</p>
        ))}
    </details>
  );
}

const HISTORY_SIZE_KEY = "opendirector.versionDialogSize";

function readStoredSize(video: boolean) {
  try {
    const all = JSON.parse(localStorage.getItem(HISTORY_SIZE_KEY) ?? "{}");
    const value = all?.[video ? "video" : "side"];
    return Number.isFinite(value?.width) && Number.isFinite(value?.height)
      ? { width: value.width, height: value.height }
      : null;
  } catch {
    return null;
  }
}

export function NodeVersionHistory({
  projectId,
  itemId,
  title,
  anchor,
  preparation,
  onRetrySave,
  readOnly = false,
  onClose,
  onApplied,
  onExported,
  exportPosition,
  kind,
}: {
  projectId: string;
  itemId: string;
  title?: string;
  kind?: string;
  anchor: DOMRect;
  preparation: Promise<void>;
  onRetrySave?: () => Promise<void>;
  readOnly?: boolean;
  onClose: () => void;
  onApplied: (referencesChanged: boolean) => void;
  onExported: (nodeId: string) => void;
  exportPosition: () => Point;
}) {
  const t = useT();
  const dialog = useRef<HTMLDialogElement>(null);
  const [viewport, setViewport] = useState(() => ({
    width: window.innerWidth,
    height: window.innerHeight,
  }));
  useEffect(() => {
    const resize = () =>
      setViewport({ width: window.innerWidth, height: window.innerHeight });
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, []);
  const [listing, setListing] = useState<VersionListing>();
  const [saving, setSaving] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [saveWarning, setSaveWarning] = useState("");
  const [retryFailed, setRetryFailed] = useState(false);
  const [retryingSave, setRetryingSave] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);
  const [selected, setSelected] = useState("");
  const [previewing, setPreviewing] = useState<string>();
  const [showDetails, setShowDetails] = useState(false);
  const [showArtifacts, setShowArtifacts] = useState(false);
  const video = kind === "video";
  const [manualSize, setManualSize] = useState(() => readStoredSize(video));
  const resizeStart = useRef<{ x: number; y: number; width: number; height: number } | null>(null);
  const [error, setError] = useState("");
  const [operation, setOperation] = useState<"apply" | "stop" | "export" | null>(null);
  const busy = operation !== null;
  const blockingJobIds = listing?.blockingJobIds ?? [];
  const [stale, setStale] = useState(false);
  const pending = useRef(false);
  const exportRequests = useRef(new Map<string, { outputId: string; position: Point }>());
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    const element = dialog.current!;
    const previous = document.activeElement as HTMLElement | null;
    element.showModal();
    return () => {
      alive.current = false;
      element.close();
      previous?.isConnected && previous.focus();
    };
  }, []);
  useEffect(() => {
    const abort = new AbortController();
    setListing(undefined);
    setSaving(true);
    setLoadError("");
    setSaveWarning("");
    setRetryFailed(false);
    setError("");
    setStale(false);
    void (async () => {
      try {
        await preparation;
      } catch (reason) {
        if (!abort.signal.aborted) setSaveWarning(errorMessage(reason));
      }
      if (abort.signal.aborted) return;
      setSaving(false);
      try {
        const value = await readVersions(projectId, itemId, video, abort.signal);
        if (abort.signal.aborted) return;
        setListing(value);
        setSelected((id) => {
          if (
            value.versions.some(
              (version) => version.asset.id === id && adoptableVersion(version),
            )
          )
            return id;
          const fallback =
            value.versions.find(
              (version) =>
                version.asset.id === value.currentAssetId &&
                adoptableVersion(version),
            ) ?? value.versions.find(adoptableVersion);
          return fallback?.asset.id ?? "";
        });
      } catch (reason) {
        if (!abort.signal.aborted) setLoadError(errorMessage(reason));
      }
    })();
    return () => abort.abort();
  }, [projectId, itemId, preparation, video, reloadToken]);
  const retrySave = async () => {
    if (!onRetrySave || retryingSave) return;
    const started = performance.now();
    setRetryingSave(true);
    try {
      await onRetrySave();
      if (!alive.current) return;
      setSaveWarning("");
      setRetryFailed(false);
      try {
        const latest = await readVersions(projectId, itemId, video);
        if (alive.current) {
          setListing(latest);
          setLoadError("");
          setStale(false);
        }
      } catch (reason) {
        if (alive.current) {
          setLoadError(errorMessage(reason));
          setStale(true);
        }
      }
    } catch (reason) {
      if (alive.current) {
        setSaveWarning(errorMessage(reason));
        setRetryFailed(true);
      }
    } finally {
      const remaining = 500 - (performance.now() - started);
      if (remaining > 0)
        await new Promise<void>((resolve) => setTimeout(resolve, remaining));
      if (alive.current) setRetryingSave(false);
    }
  };
  const apply = async (versionId?: string) => {
    const version = listing?.versions.find(
      (row) => row.asset.id === (versionId ?? selected),
    );
    if (
      !listing || !version || pending.current || retryingSave || saving ||
      saveWarning || stale || blockingJobIds.length
    )
      return;
    pending.current = true;
    setOperation("apply");
    setPreviewing(undefined);
    setError("");
    try {
      await creationClient(projectId).command(
        "canvas.applyVersion",
        {
          itemId,
          asset: assetReference(version.asset),
          referencePolicy: "follow_current",
        },
        listing.expectedVersions,
      );
      if (alive.current) onApplied(version.currentReferencesDiffer);
    } catch (reason) {
      if (alive.current) {
        // A task may have started after the version list was read.
        const latest = reason instanceof CreationCommandError &&
          reason.receipt.issues.some((issue) => issue.code === "revision_conflict")
          ? await readVersions(projectId, itemId, video).catch(() => undefined)
          : undefined;
        if (!alive.current) return;
        if (latest?.blockingJobIds?.length) setListing(latest);
        else {
          setError(t("canvasNodes.version.reopen", { message: errorMessage(reason) }));
          setStale(true);
        }
      }
    } finally {
      pending.current = false;
      if (alive.current) setOperation(null);
    }
  };
  const exportVersion = async (version: NodeVersion) => {
    if (!listing || readOnly || pending.current || !version.available || !version.inputSnapshot) return;
    const assetId = version.asset.id;
    const placement = exportRequests.current.get(assetId) ?? {
      outputId: crypto.randomUUID(), position: exportPosition(),
    };
    exportRequests.current.set(assetId, placement);
    pending.current = true;
    setOperation("export");
    setError("");
    try {
      await creationClient(projectId).command(
        "canvas.exportVersion",
        { itemId, asset: assetReference(version.asset), ...placement },
        [objectVersion("canvas_item", listing.item), objectVersion("asset", version.asset)],
      );
      exportRequests.current.delete(assetId);
      if (alive.current) onExported(placement.outputId);
    } catch (reason) {
      if (reason instanceof CreationCommandError) exportRequests.current.delete(assetId);
      if (alive.current) setError(errorMessage(reason));
    } finally {
      pending.current = false;
      if (alive.current) setOperation(null);
    }
  };
  const stopBlockingJobs = async () => {
    if (pending.current || !blockingJobIds.length || readOnly || listing?.item.locked) return;
    pending.current = true;
    setOperation("stop");
    setError("");
    try {
      const client = creationClient(projectId);
      for (const jobId of blockingJobIds) {
        if (!alive.current) return;
        await client.control(jobId, "cancel");
      }
    } catch (reason) {
      if (alive.current) setError(errorMessage(reason));
    } finally {
      if (alive.current) {
        try {
          const latest = await readVersions(projectId, itemId, video);
          if (alive.current) {
            setListing(latest);
            setStale(false);
          }
        } catch (reason) {
          if (alive.current) {
            setError(t("canvasNodes.version.reopen", { message: errorMessage(reason) }));
            setStale(true);
          }
        } finally {
          if (alive.current) setOperation(null);
        }
      }
      pending.current = false;
    }
  };
  const close = () => {
    if (!pending.current) onClose();
  };
  const adoptableVersions = (listing?.versions ?? []).filter(adoptableVersion);
  const sideVersions = video
    ? []
    : (listing?.versions ?? []).filter((version) => !adoptableVersion(version));
  const artifacts = [...sideVersions, ...(listing?.artifacts ?? [])];
  const separationTracks = artifacts.filter(isSeparationTrack);
  const hasSeparationTracks = separationTracks.length > 0;
  useEffect(() => {
    if (!listing) return;
    if ([...listing.versions, ...listing.artifacts].some(isSeparationTrack))
      setShowArtifacts(true);
  }, [listing]);
  const widthLimit = Math.max(280, viewport.width - 32);
  const heightLimit = Math.max(220, viewport.height - 32);
  const minWidth = Math.min(video ? 640 : 420, widthLimit);
  const minHeight = Math.min(video ? 420 : 240, heightLimit);
  const defaultWidth = Math.min(video ? 960 : 560, widthLimit);
  const defaultHeight = Math.min(
    video ? 690 : showArtifacts && artifacts.length ? 480 : 210,
    heightLimit,
  );
  const width = Math.round(Math.min(Math.max(manualSize?.width ?? defaultWidth, minWidth), widthLimit));
  const height = Math.round(Math.min(Math.max(manualSize?.height ?? defaultHeight, minHeight), heightLimit));
  const left = video
    ? (viewport.width - width) / 2
    : Math.max(16, Math.min(anchor.right + 12, viewport.width - width - 16));
  const top = video
    ? (viewport.height - height) / 2
    : Math.max(16, Math.min(anchor.top, viewport.height - height - 16));
  const resized = useRef<{ width: number; height: number } | null>(null);
  const resize = (nextWidth: number, nextHeight: number) => {
    const value = {
      width: Math.round(Math.min(Math.max(nextWidth, minWidth), widthLimit)),
      height: Math.round(Math.min(Math.max(nextHeight, minHeight), heightLimit)),
    };
    resized.current = value;
    setManualSize(value);
  };
  const startResize = (event: React.PointerEvent<HTMLElement>) => {
    event.preventDefault();
    event.stopPropagation();
    event.currentTarget.setPointerCapture(event.pointerId);
    resizeStart.current = { x: event.clientX, y: event.clientY, width, height };
  };
  const moveResize = (event: React.PointerEvent<HTMLElement>) => {
    const start = resizeStart.current;
    if (!start) return;
    resize(start.width + event.clientX - start.x, start.height + event.clientY - start.y);
  };
  const finishResize = (event: React.PointerEvent<HTMLElement>) => {
    if (!resizeStart.current) return;
    resizeStart.current = null;
    if (event.currentTarget.hasPointerCapture(event.pointerId))
      event.currentTarget.releasePointerCapture(event.pointerId);
    if (!resized.current) return;
    try {
      const all = JSON.parse(localStorage.getItem(HISTORY_SIZE_KEY) ?? "{}");
      all[video ? "video" : "side"] = resized.current;
      localStorage.setItem(HISTORY_SIZE_KEY, JSON.stringify(all));
    } catch {
    }
  };
  const current = adoptableVersions.find((row) => row.asset.id === selected);
  return (
    <dialog
      ref={dialog}
      className={`cw-version-dialog nodrag nopan nowheel${video ? " is-video-history" : ""}`}
      aria-label={t("canvasNodes.version.aria")}
      style={video
        ? { width, height, inset: 0, margin: "auto" }
        : { left, top, width, height }}
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          const rect = event.currentTarget.getBoundingClientRect();
          if (
            event.clientX < rect.left ||
            event.clientX > rect.right ||
            event.clientY < rect.top ||
            event.clientY > rect.bottom
          )
            close();
        }
      }}
      onKeyDown={(event) => event.stopPropagation()}
      onPointerDown={(event) => event.stopPropagation()}
    >
      <header>
        <div>
          <strong>
            {t("canvasNodes.version.title", {
              title:
                title ??
                listing?.item.title ??
                t("canvasNodes.version.nodeFallback"),
            })}
          </strong>
          <small>
            {loadError
              ? t("canvasNodes.version.loadFailed")
              : saving
                ? t("canvasNodes.version.saving")
                : listing
                  ? hasSeparationTracks
                    ? t("canvasNodes.version.countWithTracks", {
                        count: adoptableVersions.length,
                        tracks: separationTracks.length,
                      })
                    : artifacts.length
                      ? t("canvasNodes.version.countWithArtifacts", {
                          count: adoptableVersions.length,
                          artifacts: artifacts.length,
                        })
                      : t("canvasNodes.version.count", {
                          count: adoptableVersions.length,
                        })
                  : t("canvasNodes.version.loading")}
          </small>
        </div>
        <button
          className="cw-version-close"
          type="button"
          aria-label={t("canvasNodes.version.close")}
          disabled={busy}
          onClick={close}
        >
          <CanvasIcon name="close" />
        </button>
      </header>
      {saveWarning && (
        <p className="cw-version-save-warning" role="alert">
          <span>
            {t("canvasNodes.version.saveWarning")}
            <span className="cw-version-save-reason">
              {retryFailed
                ? t("canvasNodes.version.retrySaveFailed", {
                    message: saveWarning,
                  })
                : saveWarning}
            </span>
            <small className="cw-version-save-hint">
              {t("canvasNodes.version.saveWarningHint")}
            </small>
          </span>
          {onRetrySave && (
            <button
              type="button"
              disabled={retryingSave}
              onClick={() => void retrySave()}
            >
              {t(
                retryingSave
                  ? "canvasNodes.version.retryingSave"
                  : "canvasNodes.version.retrySave",
              )}
            </button>
          )}
        </p>
      )}
      {loadError && !listing ? (
        <div className="cw-version-load-error" role="alert">
          <CanvasIcon name="history" size={20} />
          <div>
            <strong>{t("canvasNodes.version.loadFailed")}</strong>
            <p>{loadError}</p>
            <small>{t("canvasNodes.version.loadFailedHint")}</small>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={() => setReloadToken((value) => value + 1)}
          >
            {t("canvasNodes.version.retryLoad")}
          </button>
        </div>
      ) : (
        <div
          className={`cw-version-list${video ? " cw-video-version-grid" : ""}`}
          role="radiogroup"
          aria-label={t("canvasNodes.version.select")}
          aria-busy={!listing || busy}
        >
          {listing && !adoptableVersions.length && (
            <p>{t("canvasNodes.version.none")}</p>
          )}
          {adoptableVersions.map((version, index) => {
            const chosen = selected === version.asset.id;
            const label = t("canvasNodes.version.item", { index: index + 1 });
            const select = () => { if (!busy) setSelected(version.asset.id); };
            const activate = (event?: React.MouseEvent<HTMLElement>) => {
              if (busy) return;
              if (event && event.detail > 1) return;
              if (
                event &&
                event.target instanceof Element &&
                event.target.closest("button, a, input, select, textarea, summary")
              )
                return;
              if (chosen && artifacts.length > 0) {
                setShowArtifacts((open) => !open);
                return;
              }
              setSelected(version.asset.id);
            };
            const applyNow = (event?: React.MouseEvent<HTMLElement>) => {
              if (busy || readOnly) return;
              if (
                event &&
                event.target instanceof Element &&
                event.target.closest(
                  "button, a, input, select, textarea, summary, video, audio",
                )
              )
                return;
              setSelected(version.asset.id);
              void apply(version.asset.id);
            };
            const isCurrent = version.asset.id === listing?.currentAssetId;
            return (
              <article
                key={version.asset.id}
                className={`cw-version-entry${chosen ? " is-selected" : ""}`}
                data-artifact-role={version.role ?? "primary"}
                data-version-asset-id={version.asset.id}
                data-current-version={isCurrent}
                title={readOnly ? undefined : t("canvasNodes.versionComposer.doubleClickApply")}
                onDoubleClick={applyNow}
                {...(!video && {
                  role: "radio",
                  "aria-label": label,
                  "aria-checked": chosen,
                  "aria-disabled": busy,
                  tabIndex: busy ? -1 : 0,
                  onClick: activate,
                  onKeyDown: (event: React.KeyboardEvent<HTMLElement>) => {
                    if (event.target === event.currentTarget && !busy &&
                        (event.key === "Enter" || event.key === " ")) {
                      event.preventDefault();
                      activate();
                    }
                  },
                })}
              >
                {video ? (
                  <VideoVersionPreview
                    projectId={projectId}
                    version={version}
                    isCurrent={isCurrent}
                    label={label}
                    chosen={chosen}
                    busy={busy}
                    onSelect={select}
                    onExport={readOnly ? undefined : () => void exportVersion(version)}
                    active={previewing === version.asset.id}
                    onPreview={(play) => {
                      if (!busy || !play)
                        setPreviewing((id) => play ? version.asset.id
                          : id === version.asset.id ? undefined : id);
                    }}
                  />
                ) : (
                  <VersionDetails
                    projectId={projectId}
                    version={version}
                    isCurrent={isCurrent}
                  />
                )}
              </article>
            );
          })}
        </div>
      )}
      {(error || blockingJobIds.length > 0) && (
        <div className="cw-version-error" role="alert">
          <span>{error || t("canvasNodes.version.blockingJobs")}</span>
          {blockingJobIds.length > 0 && !readOnly && (
            <button
              type="button"
              disabled={busy || stale || listing?.item.locked}
              onClick={() => void stopBlockingJobs()}
            >
              {operation === "stop"
                ? t("canvasNodes.version.stoppingJobs")
                : t("canvasNodes.version.stopJobs")}
            </button>
          )}
        </div>
      )}
      {!video && showArtifacts && artifacts.length > 0 && (
        <section
          className="cw-version-artifacts"
          aria-label={t(
            hasSeparationTracks
              ? "canvasNodes.version.separationTracks"
              : "canvasNodes.version.artifacts",
            { count: artifacts.length },
          )}
        >
          {hasSeparationTracks && (
            <p className="cw-version-artifacts-hint">
              {t("canvasNodes.version.separationHint")}
            </p>
          )}
          {artifacts.map((version) => (
            <ArtifactDetails
              key={version.asset.id}
              projectId={projectId}
              version={version}
              defaultOpen={isSeparationTrack(version)}
            />
          ))}
        </section>
      )}
      {video && showDetails && current && (
        <section className="cw-video-version-details" id="cw-video-version-details">
          <NodeVersionComposer projectId={projectId} version={current} />
        </section>
      )}
      <footer>
        {video && current ? (
          <button
            className="cw-video-version-details-toggle"
            aria-expanded={showDetails}
            aria-controls={showDetails ? "cw-video-version-details" : undefined}
            disabled={busy}
            onClick={() => setShowDetails((open) => !open)}
          >
            <CanvasIcon name="sliders" size={14} />
            {t(showDetails ? "canvasNodes.version.hideDetails" : "canvasNodes.version.details")}
          </button>
        ) : artifacts.length > 0 ? (
          <button
            className="cw-version-artifacts-toggle"
            aria-expanded={showArtifacts}
            disabled={busy}
            onClick={() => setShowArtifacts((open) => !open)}
          >
            <CanvasIcon name="sliders" size={14} />
            {showArtifacts
              ? t(
                  hasSeparationTracks
                    ? "canvasNodes.version.hideSeparationTracks"
                    : "canvasNodes.version.hideArtifacts",
                )
              : t(
                  hasSeparationTracks
                    ? "canvasNodes.version.separationTracks"
                    : "canvasNodes.version.artifactsCount",
                  { count: artifacts.length },
                )}
          </button>
        ) : (
          <small>{t("canvasNodes.version.hint")}</small>
        )}
        <div>
          <button
            className="cw-version-apply"
            title={video ? t("canvasNodes.version.hint") : undefined}
            disabled={
              readOnly || busy || saving || saveWarning !== "" || stale ||
              blockingJobIds.length > 0 || !current?.available ||
              listing?.item.locked ||
              !adoptableVersion(current ?? {})
            }
            onClick={() => void apply()}
          >
            {operation === "apply"
              ? t("canvasNodes.version.applying")
              : t("canvasNodes.version.apply")}
          </button>
        </div>
      </footer>
      <div
        className="cw-version-resize-handle"
        role="separator"
        aria-orientation="horizontal"
        aria-label={t("canvasNodes.version.resize")}
        title={t("canvasNodes.version.resize")}
        tabIndex={0}
        onPointerDown={startResize}
        onPointerMove={moveResize}
        onPointerUp={finishResize}
        onPointerCancel={finishResize}
        onDoubleClick={() => {
          resized.current = null;
          setManualSize(null);
          localStorage.removeItem(HISTORY_SIZE_KEY);
        }}
        onKeyDown={(event) => {
          const step = event.shiftKey ? 80 : 20;
          const delta =
            event.key === "ArrowRight" ? [step, 0]
              : event.key === "ArrowLeft" ? [-step, 0]
                : event.key === "ArrowDown" ? [0, step]
                  : event.key === "ArrowUp" ? [0, -step]
                    : null;
          if (!delta) return;
          event.preventDefault();
          resize(width + delta[0], height + delta[1]);
        }}
      >
        <CanvasIcon name="sliders" size={12} />
      </div>
    </dialog>
  );
}
