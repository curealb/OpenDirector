import {
  useCallback,
  useDeferredValue,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { Asset, ProjectSnapshot } from "../../contracts/generated.ts";
import {
  creationClient,
  creationPath,
  objectVersion,
} from "../../backend/creationClient.ts";
import { errorMessage, json, request } from "../../backend/api.ts";
import { classifyImportFile } from "../media-tools/editorMedia.ts";
import { readImportBatch } from "./importBatch.ts";
import type { Point } from "../providers/model.ts";
import { findAssetItem, showExistingItem, showNewAssetItem } from "../canvas/canvasAssetPlacement.ts";
import { CanvasIcon } from "../canvas/CanvasIcon.tsx";
import {
  AssetThumbnail,
  HoverPreview,
  type AssetPreview,
} from "./CreationAssetPreview.tsx";
import "./creation-assets.css";
import { useT } from "../../i18n/I18nProvider.tsx";
import { PREVIEW_LABEL_KEYS } from "../canvas/creationPreviewText.ts";
import type { MessageKey } from "../../i18n/types.ts";

interface Usage {
  assetId: string;
  used: boolean;
  reasons: { type: string; id: string }[];
  hiddenItemIds: string[];
}
interface Row {
  asset: Asset;
  usage: Usage;
  owners: { itemId: string; title: string; visible: boolean }[];
  specId: string | null;
  createdOrder: number;
  categories: string[];
}
type Category =
  | "all"
  | "image"
  | "video"
  | "audio"
  | "text"
  | "subject"
  | "timeline";
const CATEGORIES: readonly { id: Category; label: MessageKey }[] = [
  { id: "all", label: "canvasNodes.assets.all" },
  { id: "image", label: "canvasNodes.assets.image" },
  { id: "video", label: "canvasNodes.assets.video" },
  { id: "audio", label: "canvasNodes.assets.audio" },
  { id: "text", label: "canvasNodes.assets.text" },
  { id: "subject", label: "canvasNodes.assets.subject" },
  { id: "timeline", label: "canvasNodes.assets.timeline" },
] as const;
interface Listing {
  items: Row[];
  nodes: NodeRow[];
  total: number;
  eventCursor: number;
  counts: Record<Category, number>;
}
type Loaded = Omit<Listing, "counts">;
/** Pages from different project revisions are retried this many times before
 * the list reports that the project changed. */
const CHANGED_RETRIES = 2;
/** A refresh of the open list waits this long after the previous read ends,
 * so a busy project reads it at most once per gap instead of once per event. */
const REFRESH_GAP_MS = 2000;
/** The parts of a snapshot the asset list is computed from: assets, the
 * canvas nodes that own them (title, visibility, binding), current results,
 * pinned references and the editor documents listed or counted as usage.
 * Moving, resizing or restyling nodes leaves it unchanged. */
function listingFingerprint(snapshot: ProjectSnapshot) {
  return JSON.stringify([
    snapshot.undoClearedThrough,
    snapshot.assets.map((asset) => [asset.id, asset.name, asset.kind]),
    snapshot.canvasItems.map((item) => [
      item.id,
      item.kind,
      item.title,
      item.visible,
      item.parentId,
      item.binding,
    ]),
    snapshot.generationSpecs.map((spec) => [spec.id, spec.currentResultId]),
    snapshot.results.map((result) => [result.id, result.asset.assetId]),
    snapshot.references.map((ref) => [
      ref.id,
      ref.active,
      ref.binding === "pinned" ? ref.source.assetId : null,
    ]),
    snapshot.editorDocuments.map((document) => [
      document.id,
      document.revision,
    ]),
  ]);
}
interface NodeRow {
  itemId: string;
  title: string;
  kind: "subject" | "timeline";
  visible: boolean;
  asset: Asset | null;
  previewLabel: string;
}
interface Impact {
  fingerprint: string;
  usage: Usage[];
  canDelete: boolean;
  clearsAllUndoRedo: boolean;
  hiddenItemIds: string[];
}

/** OpenDirector's asset management layout without its independent preview branch. */
export function CreationAssetList({
  projectId,
  anchor,
  hidden = false,
  onClose,
  actions,
}: {
  projectId: string;
  anchor: HTMLElement | null;
  hidden?: boolean;
  onClose: () => void;
  actions:
    | { kind: "preview"; onPreview: (asset: Asset) => void }
    | { kind: "canvas"; onLocate: (id: string) => void; position: Point }
    | {
        kind: "chat";
        referenceDisabled: boolean;
        onReference: (asset: Asset) => void;
        onCreateTimeline: () => Promise<string>;
        onOpenTimeline: (itemId: string) => Promise<void>;
      };
}) {
  const t = useT();
  const previewLabel = (label: string) => {
    const key = PREVIEW_LABEL_KEYS[label];
    return key ? t(key) : label;
  };
  const [text, setText] = useState(""),
    [visibility, setVisibility] = useState("all");
  // Filtering runs in the browser over the loaded list, so typing never waits
  // for the server; the deferred value keeps long lists from blocking input.
  const query = useDeferredValue(text);
  const [category, setCategory] = useState<Category>("all");
  const [preview, setPreview] = useState<AssetPreview | null>(null);
  const previewTimer = useRef<number | undefined>(undefined);
  const clearPreview = useCallback(() => {
    window.clearTimeout(previewTimer.current);
    setPreview(null);
  }, []);
  useEffect(() => {
    window.addEventListener("resize", clearPreview);
    return () => {
      window.removeEventListener("resize", clearPreview);
      window.clearTimeout(previewTimer.current);
    };
  }, [clearPreview]);
  const showPreview = (
    button: HTMLButtonElement,
    value: Omit<AssetPreview, "anchor">,
  ) => {
    clearPreview();
    const panel = dialog.current!.getBoundingClientRect();
    const bounds = button.getBoundingClientRect();
    const anchor = new DOMRect(
      panel.left,
      bounds.top,
      panel.width,
      bounds.height,
    );
    previewTimer.current = window.setTimeout(
      () => setPreview({ ...value, anchor }),
      200,
    );
  };
  const rowsId = useId();
  const [loading, setLoading] = useState(true);
  // The whole unfiltered listing; search, visibility and type only narrow it.
  const [loaded, setLoaded] = useState<Loaded | null>(null),
    [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [importing, setImporting] = useState(false);
  const [revision, setRevision] = useState(0);
  // The project whose complete list is on screen, and whether it changed
  // again while a load was already running.
  const shown = useRef<string | null>(null);
  const reading = useRef(false),
    stale = useRef(false);
  // A background refresh failed; the rows on screen are kept but may be old.
  const [outdated, setOutdated] = useState(false);
  const loadFinished = useRef(0);
  const refreshTimer = useRef<number | undefined>(undefined);
  const scheduleRefresh = useCallback(() => {
    if (refreshTimer.current !== undefined) return;
    refreshTimer.current = window.setTimeout(
      () => {
        refreshTimer.current = undefined;
        if (reading.current) stale.current = true;
        else if (shown.current === projectId) setRevision((n) => n + 1);
      },
      Math.max(0, loadFinished.current + REFRESH_GAP_MS - Date.now()),
    );
  }, [projectId]);
  const [selected, setSelected] = useState<string[]>([]),
    [busy, setBusy] = useState(false),
    [attempt, setAttempt] = useState(0);
  const [deleting, setDeleting] = useState<{
    ids: string[];
    impact: Impact;
  } | null>(null);
  const dialog = useRef<HTMLElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const importController = useRef<AbortController | null>(null);
  useLayoutEffect(() => {
    if (actions.kind === "preview") importController.current?.abort();
  }, [actions.kind]);
  const [createdTimelineId, setCreatedTimelineId] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  useEffect(() => {
    if (hidden) return;
    const dismiss = (event: PointerEvent) => {
      if (busy || !(event.target instanceof Node)) return;
      if (
        !dialog.current?.contains(event.target) &&
        !anchor?.contains(event.target)
      )
        onClose();
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || busy) return;
      event.preventDefault();
      event.stopPropagation();
      if (
        event.target instanceof Node &&
        dialog.current?.contains(event.target)
      )
        anchor?.querySelector("button")?.focus();
      onClose();
    };
    document.addEventListener("pointerdown", dismiss, true);
    document.addEventListener("keydown", escape, true);
    return () => {
      document.removeEventListener("pointerdown", dismiss, true);
      document.removeEventListener("keydown", escape, true);
    };
  }, [anchor, busy, hidden, onClose]);
  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    // A refresh keeps the current rows on screen until the new list is whole.
    const refreshing = shown.current === projectId;
    if (!refreshing) {
      shown.current = null;
      setLoaded(null);
      setOutdated(false);
    }
    // This read sees every change made so far, so a refresh waiting for the
    // gap is no longer needed.
    window.clearTimeout(refreshTimer.current);
    refreshTimer.current = undefined;
    reading.current = true;
    stale.current = false;
    setLoading(true);
    setError("");
    void (async () => {
      let rows: Row[] = [];
      let nodes: NodeRow[] = [];
      let total = Infinity,
        cursor = 0,
        retries = 0;
      while (rows.length + nodes.length < total) {
        const page = await request<Listing>(
          `${creationPath(projectId)}/asset-list?offset=${rows.length + nodes.length}&limit=200`,
          { signal: controller.signal },
        );
        if ((rows.length || nodes.length) && page.eventCursor !== cursor) {
          // Pages from different project revisions never form one list.
          if (retries++ >= CHANGED_RETRIES)
            throw new Error(t("canvasNodes.assets.changed"));
          rows = [];
          nodes = [];
          total = Infinity;
          continue;
        }
        rows.push(...page.items);
        nodes.push(...(page.nodes ?? []));
        total = page.total;
        cursor = page.eventCursor;
        if (active && !refreshing)
          setLoaded({
            items: [...rows],
            nodes: [...nodes],
            total,
            eventCursor: cursor,
          });
        if (!page.items.length && !page.nodes?.length) break;
      }
      if (active) {
        setLoaded({ items: rows, nodes, total, eventCursor: cursor });
        shown.current = projectId;
        reading.current = false;
        loadFinished.current = Date.now();
        setLoading(false);
        setOutdated(false);
        if (stale.current) scheduleRefresh();
      }
    })().catch((reason) => {
      if (!active) return;
      reading.current = false;
      loadFinished.current = Date.now();
      setLoading(false);
      if (refreshing) {
        // A failed refresh keeps the list on screen and marks it as possibly
        // old; the next project change refreshes it again.
        setOutdated(true);
        if (stale.current) scheduleRefresh();
        return;
      }
      shown.current = null;
      setLoaded(null);
      setError(errorMessage(reason));
    });
    return () => {
      active = false;
      controller.abort();
    };
  }, [projectId, attempt, revision, scheduleRefresh]);
  // Reload when a change to the project can change the list while it is open,
  // e.g. an agent adds media. Other events, such as moving nodes, are ignored.
  // A change during a load reloads once that load is done, and reloads keep
  // REFRESH_GAP_MS apart, so a busy project cannot keep the list reading.
  useEffect(() => {
    const client = creationClient(projectId);
    let seen = client.snapshot ? listingFingerprint(client.snapshot) : "";
    const stop = client.listen((snapshot) => {
      const next = listingFingerprint(snapshot);
      if (next === seen) return;
      seen = next;
      if (reading.current) stale.current = true;
      else if (shown.current === projectId) scheduleRefresh();
    });
    return () => {
      stop();
      window.clearTimeout(refreshTimer.current);
      refreshTimer.current = undefined;
    };
  }, [projectId, scheduleRefresh]);
  const listing = useMemo(() => {
    if (!loaded) return null;
    // Like the server's asset search: name or owning node title, ignoring
    // case. toLowerCase is close to Python's casefold but not identical
    // (casefold also folds "ß" to "ss").
    const needle = query.toLowerCase();
    const items = loaded.items.filter(
      (row) =>
        (visibility === "all" ||
          row.owners.some((owner) => owner.visible) ===
            (visibility === "visible")) &&
        (row.asset.name.toLowerCase().includes(needle) ||
          row.owners.some((owner) =>
            owner.title.toLowerCase().includes(needle),
          )),
    );
    const nodes = loaded.nodes.filter(
      (row) =>
        (visibility === "all" || row.visible === (visibility === "visible")) &&
        row.title.toLowerCase().includes(needle),
    );
    const counts = Object.fromEntries(
      CATEGORIES.map((entry) => [entry.id, 0]),
    ) as Record<Category, number>;
    counts.all = items.length + nodes.length;
    for (const row of items)
      for (const kind of row.categories)
        if (kind !== "all" && kind in counts) counts[kind as Category] += 1;
    for (const row of nodes) counts[row.kind] += 1;
    return {
      items:
        category === "all"
          ? items
          : items.filter((row) => row.categories.includes(category)),
      nodes:
        category === "all"
          ? nodes
          : nodes.filter((row) => row.kind === category),
      counts,
    };
  }, [loaded, query, visibility, category]);
  useEffect(() => {
    if (loading || !listing) return;
    setSelected((ids) => {
      const next = ids.filter((id) =>
        listing.items.some((row) => row.asset.id === id),
      );
      return next.length === ids.length ? ids : next;
    });
  }, [listing, loading]);
  useEffect(clearPreview, [category, query, visibility, clearPreview]);
  const perform = async (action: () => Promise<void>) => {
    setBusy(true);
    setActionError("");
    try {
      await action();
    } catch (reason) {
      if (alive.current) setActionError(errorMessage(reason));
    } finally {
      if (alive.current) setBusy(false);
    }
  };
  const inspect = async (ids: string[]) => {
    let impact = await request<Impact>(
      `${creationPath(projectId)}/asset-delete-preview`,
      json("POST", { assetIds: ids }),
    );
    const onlyUndo = impact.usage.every((entry) =>
      entry.reasons.every((reason) => reason.type === "undo_history"),
    );
    if (!impact.canDelete && onlyUndo)
      impact = await request<Impact>(
        `${creationPath(projectId)}/asset-delete-preview`,
        json("POST", { assetIds: ids, clearHistory: true }),
      );
    if (alive.current) setDeleting({ ids, impact });
  };
  const destroy = async () => {
    if (!deleting) return;
    const client = creationClient(projectId);
    await client.refresh();
    const versions = [
      ...client.snapshot.assets
        .filter((a) => deleting.ids.includes(a.id))
        .map((a) => objectVersion("asset", a)),
      ...client.snapshot.canvasItems
        .filter((i) => deleting.impact.hiddenItemIds.includes(i.id))
        .map((i) => objectVersion("canvas_item", i)),
    ];
    await client.command(
      "asset.delete",
      {
        assetIds: deleting.ids,
        clearHistory: deleting.impact.clearsAllUndoRedo,
      },
      versions,
      deleting.impact.fingerprint,
    );
    if (alive.current) {
      // The receipt confirms the deletion; drop the rows now instead of
      // leaving them on screen until the refreshed list arrives.
      const removed = new Set(deleting.ids);
      setLoaded((current) => {
        if (!current) return current;
        const items = current.items.filter((row) => !removed.has(row.asset.id));
        return {
          ...current,
          items,
          total: current.total - (current.items.length - items.length),
        };
      });
      setDeleting(null);
      setSelected([]);
      setAttempt((n) => n + 1);
    }
  };
  const importFiles = async (files: File[]) => {
    const client = creationClient(projectId);
    setImporting(true);
    const controller = new AbortController();
    importController.current = controller;
    try {
      const { failures } = await readImportBatch(files, async (file, signal) => {
        await client.importBlob(file, file.name, classifyImportFile(file).kind, undefined, undefined, signal);
      }, controller.signal);
      if (failures.length) throw new Error(failures.map(({ name, message }) =>
        t("canvas.workspace.toast.assetIssue", { name, reason: message }),
      ).join(t("canvas.workspace.list.separator")));
    } catch (cause) {
      if (!controller.signal.aborted) throw cause;
    } finally {
      importController.current = null;
      if (alive.current) {
        setAttempt((value) => value + 1);
        setImporting(false);
      }
    }
  };
  const open = async (row: Row) => {
    if (actions.kind === "preview") {
      onClose();
      actions.onPreview(row.asset);
      return;
    }
    if (actions.kind === "chat") {
      actions.onReference(row.asset);
      onClose();
      return;
    }
    const client = creationClient(projectId);
    await client.refresh();
    const item = findAssetItem(client.snapshot, row.asset.id);
    if (row.owners.length && !item) {
      setAttempt((n) => n + 1);
      throw new Error(t("canvasNodes.assets.versionChanged"));
    }
    const itemId = item ? await showExistingItem(client, item)
      : await showNewAssetItem(client, row.asset, actions.position, row.specId);
    actions.onLocate(itemId);
    onClose();
  };
  const openNode = async (row: NodeRow) => {
    if (actions.kind === "preview") {
      if (row.asset) actions.onPreview(row.asset);
      onClose();
      return;
    }
    if (actions.kind === "chat") {
      if (row.kind === "timeline") await actions.onOpenTimeline(row.itemId);
      else if (row.asset) actions.onReference(row.asset);
      onClose();
      return;
    }
    const client = creationClient(projectId);
    await client.refresh();
    const item = client.snapshot.canvasItems.find(
      (item) => item.id === row.itemId,
    );
    if (!item) {
      setAttempt((value) => value + 1);
      throw new Error(t("canvasNodes.assets.nodeChanged"));
    }
    await showExistingItem(client, item);
    actions.onLocate(item.id);
    onClose();
  };
  const labels: Record<string, MessageKey> = {
    visible_canvas_item: "canvasNodes.assets.role.visibleCanvasItem",
    reference: "canvasNodes.assets.role.reference",
    job: "canvasNodes.assets.role.job",
    result: "canvasNodes.assets.role.result",
    editor_document: "canvasNodes.assets.role.editorDocument",
    asset_provenance: "canvasNodes.assets.role.assetProvenance",
    undo_history: "canvasNodes.assets.role.undoHistory",
    unresolved_reference: "canvasNodes.assets.role.unresolvedReference",
  };
  return (
    <>
      <aside
        ref={dialog}
        hidden={hidden}
        aria-busy={busy || loading}
        className="cw-creation-assets nodrag nopan nowheel"
        data-actions={actions.kind}
        role="dialog"
        aria-label={t("canvasNodes.assets.title")}
        onKeyDown={(event) => event.stopPropagation()}
        onWheel={(event) => event.stopPropagation()}
        onMouseLeave={clearPreview}
      >
        <header>
          <h2>
            {deleting
              ? t("canvasNodes.assets.deleteTitle")
              : t("canvasNodes.assets.title")}
          </h2>
          <button
            aria-label={t("canvasNodes.assets.close")}
            disabled={busy}
            onClick={onClose}
          >
            <CanvasIcon name="close" />
          </button>
        </header>
        {deleting ? (
          <>
            <p>
              {t("canvasNodes.assets.deleteConfirm", {
                count: deleting.ids.length,
              })}
            </p>
            {deleting.impact.hiddenItemIds.length > 0 && (
              <p>{t("canvasNodes.assets.deleteHiddenKeep")}</p>
            )}
            {!deleting.impact.canDelete ? (
              <>
                <p>{t("canvasNodes.assets.deleteDependencies")}</p>
                <ul>
                  {deleting.impact.usage.flatMap((entry) =>
                    entry.reasons.map((reason) => (
                      <li key={`${entry.assetId}:${reason.type}:${reason.id}`}>
                        {t(labels[reason.type] ?? "canvasNodes.assets.fallback")}{" "}
                        ·{" "}
                        {reason.id.slice(0, 8)}
                      </li>
                    )),
                  )}
                </ul>
              </>
            ) : (
              deleting.impact.clearsAllUndoRedo && (
                <p role="note">
                  {t("canvasNodes.assets.deleteUndoWarning")}
                </p>
              )
            )}
            <footer>
              <button disabled={busy} onClick={() => setDeleting(null)}>
                {t("canvasNodes.assets.back")}
              </button>
              {deleting.impact.canDelete && (
                <button disabled={busy} onClick={() => void perform(destroy)}>
                  {deleting.impact.clearsAllUndoRedo
                    ? t("canvasNodes.assets.deleteAndClear")
                    : t("canvasNodes.assets.confirmDelete")}
                </button>
              )}
            </footer>
          </>
        ) : (
          <>
            {actions.kind === "chat" && (
              <div className="cw-project-asset-actions">
                <button disabled={busy} onClick={() => fileInput.current?.click()}>
                  {t(importing ? "workspaceModes.importingMedia" : "workspaceModes.importMedia")}
                </button>
                <input ref={fileInput} hidden type="file" multiple data-project-import
                  accept="image/*,.heic,.heif,video/*,audio/*,text/*,.md,.txt"
                  aria-label={t("workspaceModes.importMedia")}
                  onChange={(event) => {
                    const files = Array.from(event.target.files ?? []);
                    event.target.value = "";
                    if (files.length) void perform(() => importFiles(files));
                  }}
                />
                <button disabled={busy} data-create-timeline onClick={() => void perform(async () => {
                  const itemId = createdTimelineId ?? await actions.onCreateTimeline();
                  if (!alive.current) return;
                  // Creation has committed. An opening failure must retry this item.
                  setCreatedTimelineId(itemId);
                  await actions.onOpenTimeline(itemId);
                  onClose();
                })}>
                  {t(createdTimelineId ? "workspaceModes.retryOpenTimeline" : "workspaceModes.createTimeline")}
                </button>
              </div>
            )}
            <div className="cw-creation-asset-filters">
              <input
                autoFocus
                aria-label={t("canvasNodes.assets.search")}
                placeholder={t("canvasNodes.assets.searchPlaceholder")}
                value={text}
                onChange={(event) => setText(event.target.value)}
              />
              <select
                aria-label={t("canvasNodes.assets.visibility")}
                value={visibility}
                onChange={(event) => setVisibility(event.target.value)}
              >
                <option value="all">{t("canvasNodes.assets.all")}</option>
                <option value="visible">
                  {t("canvasNodes.assets.visible")}
                </option>
                <option value="hidden">
                  {t("canvasNodes.assets.hidden")}
                </option>
              </select>
            </div>
            <div
              className="cw-creation-asset-categories"
              role="tablist"
              aria-label={t("canvasNodes.assets.type")}
              onKeyDown={(event) => {
                const index = CATEGORIES.findIndex(
                  (entry) => entry.id === category,
                );
                const next =
                  event.key === "ArrowRight"
                    ? (index + 1) % CATEGORIES.length
                    : event.key === "ArrowLeft"
                      ? (index + CATEGORIES.length - 1) % CATEGORIES.length
                      : event.key === "Home"
                        ? 0
                        : event.key === "End"
                          ? CATEGORIES.length - 1
                          : -1;
                if (next < 0) return;
                event.preventDefault();
                setCategory(CATEGORIES[next].id);
                event.currentTarget
                  .querySelectorAll<HTMLButtonElement>("button")
                  [next]?.focus();
              }}
            >
              {CATEGORIES.map((entry) => (
                <button
                  key={entry.id}
                  type="button"
                  role="tab"
                  aria-selected={category === entry.id}
                  aria-label={`${t(entry.label)} ${listing?.counts?.[entry.id] ?? 0}`}
                  aria-controls={rowsId}
                  tabIndex={category === entry.id ? 0 : -1}
                  onClick={() => setCategory(entry.id)}
                >
                  {t(entry.label)}
                  <span>{listing?.counts?.[entry.id] ?? 0}</span>
                </button>
              ))}
            </div>
            {loading && !error && (
              <p role="status">
                {t("canvasNodes.assets.loading")}
                {loaded &&
                  loaded.items.length + loaded.nodes.length < loaded.total &&
                  t("canvasNodes.assets.progress", {
                    shown: loaded.items.length + loaded.nodes.length,
                    total: loaded.total,
                  })}
              </p>
            )}
            {outdated && !loading && !error && (
              <p role="status">
                {t("canvasNodes.assets.outdated")}
                <button
                  disabled={busy}
                  onClick={() => setAttempt((n) => n + 1)}
                >
                  {t("canvasNodes.assets.reload")}
                </button>
              </p>
            )}
            <div
              id={rowsId}
              className="cw-creation-asset-rows"
              aria-label={t("canvasNodes.assets.items")}
              onScroll={clearPreview}
            >
              {listing?.nodes.map((row) => (
                <div key={row.itemId} className="cw-creation-asset-row">
                  <span
                    className="cw-creation-asset-checkbox-space"
                    aria-hidden="true"
                  />
                  <button
                    className="cw-creation-asset-open"
                    aria-describedby={
                      preview?.id === row.itemId
                        ? `asset-preview-${row.itemId}`
                        : undefined
                    }
                    data-open-timeline={actions.kind === "chat" && row.kind === "timeline" ? row.itemId : undefined}
                    disabled={busy || (actions.kind === "preview" && !row.asset) || (actions.kind === "chat" && row.kind !== "timeline" && (!row.asset || actions.referenceDisabled))}
                    onClick={() => void perform(() => openNode(row))}
                    onMouseEnter={(event) =>
                      showPreview(event.currentTarget, {
                        id: row.itemId,
                        name: row.title,
                        kind: row.kind,
                        label: previewLabel(row.previewLabel),
                        asset: row.asset,
                      })
                    }
                    onFocus={(event) =>
                      showPreview(event.currentTarget, {
                        id: row.itemId,
                        name: row.title,
                        kind: row.kind,
                        label: previewLabel(row.previewLabel),
                        asset: row.asset,
                      })
                    }
                    onMouseLeave={clearPreview}
                    onBlur={clearPreview}
                  >
                    {row.asset ? (
                      <AssetThumbnail projectId={projectId} asset={row.asset} />
                    ) : (
                      <span
                        className="cw-creation-asset-thumbnail"
                        aria-hidden="true"
                      >
                        <CanvasIcon name={row.kind} size={24} />
                      </span>
                    )}
                    <span className={row.visible ? undefined : "is-removed"}>
                      {row.title}
                    </span>
                    <small>
                      {actions.kind === "preview"
                        ? row.asset && t("assistant.result.preview")
                        : actions.kind === "chat"
                        ? t(row.kind === "timeline" ? "canvas.workspace.menu.openEditor" : "workspaceModes.referenceAsset")
                        : row.visible
                        ? t("canvasNodes.assets.locate")
                        : t("canvasNodes.assets.restore")}
                    </small>
                  </button>
                </div>
              ))}
              {listing?.items.map((row) => {
                const owner =
                  row.owners.find((owner) => owner.visible) ?? row.owners[0];
                const name = owner?.title.trim() || row.asset.name;
                return (
                  <div key={row.asset.id} className="cw-creation-asset-row">
                    {actions.kind === "canvas" && <input
                      type="checkbox"
                      aria-label={t("canvasNodes.assets.select", { name })}
                      checked={selected.includes(row.asset.id)}
                      disabled={
                        busy ||
                        (!selected.includes(row.asset.id) &&
                          selected.length >= 100)
                      }
                      onChange={() =>
                        setSelected((ids) =>
                          ids.includes(row.asset.id)
                            ? ids.filter((id) => id !== row.asset.id)
                            : [...ids, row.asset.id],
                        )
                      }
                    />}
                    <button
                      className="cw-creation-asset-open"
                      aria-describedby={
                        preview?.id === row.asset.id
                          ? `asset-preview-${row.asset.id}`
                          : undefined
                      }
                      title={row.asset.name}
                      data-reference-asset={actions.kind === "chat" ? row.asset.id : undefined}
                      disabled={busy || (actions.kind === "chat" && (actions.referenceDisabled || row.asset.kind === "file"))}
                      onClick={() => void perform(() => open(row))}
                      onMouseEnter={(event) =>
                        showPreview(event.currentTarget, {
                          id: row.asset.id,
                          name,
                          label:
                            CATEGORIES.find(
                              (entry) => entry.id === row.asset.kind,
                          )?.label
                            ? t(
                                CATEGORIES.find(
                                  (entry) => entry.id === row.asset.kind,
                                )!.label,
                              )
                            : t("canvasNodes.assets.fallback"),
                          kind: row.asset.kind,
                          asset: row.asset,
                        })
                      }
                      onFocus={(event) =>
                        showPreview(event.currentTarget, {
                          id: row.asset.id,
                          name,
                          label:
                            CATEGORIES.find(
                              (entry) => entry.id === row.asset.kind,
                          )?.label
                            ? t(
                                CATEGORIES.find(
                                  (entry) => entry.id === row.asset.kind,
                                )!.label,
                              )
                            : t("canvasNodes.assets.fallback"),
                          kind: row.asset.kind,
                          asset: row.asset,
                        })
                      }
                      onMouseLeave={clearPreview}
                      onBlur={clearPreview}
                    >
                      <AssetThumbnail projectId={projectId} asset={row.asset} />
                      <span
                        className={owner && !owner.visible ? "is-removed" : undefined}
                      >
                        {name}
                      </span>
                      <small>
                        {actions.kind === "preview"
                          ? t("assistant.result.preview")
                          : actions.kind === "chat"
                          ? t("workspaceModes.referenceAsset")
                          : owner?.visible
                          ? t("canvasNodes.assets.locate")
                          : owner
                            ? t("canvasNodes.assets.restore")
                            : t("canvasNodes.assets.show")}
                      </small>
                    </button>
                  </div>
                );
              })}
              {listing && !listing.items.length && !listing.nodes.length && (
                <p>
                  {text || visibility !== "all" || category !== "all"
                    ? t("canvasNodes.assets.noneMatch")
                    : t("canvasNodes.assets.empty")}
                </p>
              )}
            </div>
            {actions.kind === "canvas" && (!!listing?.items.length || !!selected.length) && (
              <footer>
                <button
                  disabled={busy || !listing?.items.length}
                  onClick={() =>
                    setSelected(
                      listing!.items.slice(0, 100).map((row) => row.asset.id),
                    )
                  }
                >
                  {t("canvasNodes.assets.selectAll")}
                </button>
                {!!selected.length && (
                  <button disabled={busy} onClick={() => setSelected([])}>
                    {t("canvasNodes.assets.clearSelection")}
                  </button>
                )}
                {!!selected.length && (
                  <button
                    disabled={busy}
                    onClick={() => void perform(() => inspect(selected))}
                  >
                    {t("canvasNodes.assets.deleteSelected", {
                      count: selected.length,
                    })}
                  </button>
                )}
              </footer>
            )}
          </>
        )}
        {(error || actionError) && (
          <p role="alert">
            {actionError || error}
            <button
              disabled={busy}
              onClick={() => {
                setActionError("");
                if (deleting) void perform(() => inspect(deleting.ids));
                else setAttempt((n) => n + 1);
              }}
            >
              {t("canvasNodes.assets.reload")}
            </button>
          </p>
        )}
      </aside>
      {!hidden && preview && (
        <HoverPreview
          key={preview.id}
          projectId={projectId}
          preview={preview}
        />
      )}
    </>
  );
}
