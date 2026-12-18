import { useEffect, useRef } from "react";
import { flushSync } from "react-dom";
import { errorMessage } from "../../../backend/api.ts";

import {
  canvasSources,
  copyCanvasSource,
  copySubjectAsset,
  type CanvasSource,
} from "../../../backend/canvasSources";
import { creationClient } from "../../../backend/creationClient.ts";
import { getEditingState } from "../../../backend/editSession.ts";
import { fingerprint } from "../../../backend/generation.ts";

import {
  backUpLibrarySubject,
  copyLibrarySubjects,
} from "../../../backend/subjectLibrary.ts";
import { importWorkspaceDocument, prefetchWorkspaceProjects, workspaceProjection } from "../../../backend/workspace";
import { downloadFile, downloadFilename } from "../../library/assets";
import { referenceIssueText, referenceIssue } from "../connectionPolicy";

import { classifyImportFile } from "../../media-tools/editorMedia";
import { lockedNodeIds } from "../hierarchy";
import { readImportBatch } from "../../library/importBatch";
import {
  itemBlob,
  itemToResource,
  withMediaSuffix,
  type LibraryItem,
} from "../../library/libraryClient";
import { type SubjectImportChoice } from "../../library/SubjectImportDialog";
import { applyCommand, createNode, nextNodeTitle, type CanvasCommand, type CanvasNode, type CanvasResource, type Point } from "../../providers/model";
import { copySelection, cutSelection, deleteSelection, groupDescendants, groupSelection, pasteFragment, ungroupSelection, type CanvasFragment } from "../operations";
import { createZip } from "../../library/zipArchive";

import { buildCanvasArchive, readCanvasArchive } from "../../library/canvasArchive.ts";
import {
  canvasClipboardFormats,
  canvasClipboardId,
  clipboardHtmlImage,
  loadClipboardImage,
  readSystemClipboard,
  snapshotClipboard,
  writeClipboardEvent,
  writeClipboardFromMenu,
  type CanvasClipboardSnapshot,
} from "../canvasSystemClipboard.ts";
import {
  captureClipboardMedia,
  transferClipboardMedia,
  type RegisterMedia,
} from "../clipboardMedia.ts";
import { resourceNodeData } from "../../library/projectAssets";
import { persistCurrentDocument } from "../projectManagement";
import {
  readSharedCanvasClipboard,
  sharedCanvasClipboardId,
  writeSharedCanvasClipboard,
  type SharedCanvasClipboard,
} from "../sharedCanvasClipboard.ts";
import { measureSubjectNodeHeight } from "../../library/subjectLayoutMeasurement.ts";
import {
  librarySubjectCommand,
  mergeLibrarySubjectImport,
  subjectImportSelection,
  subjectTargetIdentity,
} from "../../library/subjectLibraryImport.ts";
import { subjectWithResource, type SubjectMediaSlot } from "../../library/subjectMedia.ts";
import { importedNodeIds, uploadPickerPlan, uploadTargetUnchanged } from "./entryPoints.ts";
import { importLinkedVideo } from "./linkImport.ts";

import { assertUpload } from "../../library/uploadPolicy.ts";
import { prefetchLibrary } from "../../library/libraryPrefetch";
import type { WorkspaceRuntime } from "./runtimeTypes.ts";
import { assetSource, parseAssetSource } from "../../../backend/assetSource.ts";

const MAX_CLIPBOARD_TEXT_BYTES = 1024 * 1024;

export function useWorkspaceTransfer(rt: WorkspaceRuntime, readOnly: boolean) {
  const {
    center,
    change,
    command,
    commitCanvasCommand,
    doc,
    editing,
    fileInput,
    generationByNode,
    historyRef,
    importAbort,
    lockedIds,
    mounted,
    notify,
    panel,
    persist,
    preview,
    projectInstallVersion,
    ready,
    referenceTarget,
    resultBinding,
    resultInput,
    root,
    saveError,
    selectedEdges,
    selectedRef,
    setMenu,
    setPanel,
    setSelected,
    setSelectedEdges,
    setSubjectLibraryBusy,
    subjectImport,
    subjectLibraryBusy,
    switchDocument,
    switchPending,
    t,
    uploadSource,
    uploadTarget,
  } = rt;
  const receivedClipboard = useRef<{
    id: string;
    pending: Promise<SharedCanvasClipboard | null>;
  } | null>(null);
  const clipboard = useRef<(SharedCanvasClipboard & { installedAt: number }) | null>(null);
  const pasteOffset = useRef({ id: "", count: 0 });

  useEffect(() => {
    if (ready) prefetchWorkspaceProjects();
  }, [ready]);
  useEffect(() => {
    if (ready && panel === "assets") prefetchLibrary(doc.id);
  }, [ready, panel, doc.id]);

  /** Copies a picked resource onto the current canvas as independent nodes. */
  const importCanvasResource = async (resource: CanvasResource) => {
    const current = historyRef.current.present;
    const where = center();
    const node = createNode(
      resource.kind,
      { x: where.x - 160, y: where.y - 140 },
      resourceNodeData(resource),
    );
    const next = applyCommand(current, { type: "add-nodes", nodes: [node] });
    if (!(await persist(next)))
      throw new Error(saveError.current || t("canvas.workspace.error.importUnsaved"));
    if (historyRef.current.present.id !== current.id) return;
    change((latest) => mergeLibrarySubjectImport(latest, current, next));
    setSelected([node.id]);
    referenceTarget.current = null;
    setPanel(null);
    notify(t("canvas.workspace.toast.resourceCopied"));
  };

  const importUrl = async (url: string, point?: Point, signal?: AbortSignal) => {
    const documentId = historyRef.current.present.id;
    const outcome = await importLinkedVideo(signal, {
      register: () => creationClient(documentId).importUrl(url, crypto.randomUUID(), signal),
      resolve: (ref) => workspaceProjection(documentId).resource(ref),
      sameDocument: () => historyRef.current.present.id === documentId,
      place: (resource) => {
        const where = point ?? center();
        const node = createNode(
          resource.kind,
          { x: where.x - 176, y: where.y - 130 },
          resourceNodeData(resource),
        );
        command({ type: "add-nodes", nodes: [node] });
        setSelected([node.id]);
      },
    });
    const title = outcome.resource.title;
    if (outcome.status === "switched") notify(t("canvas.workspace.toast.importCancelledSwitched"));
    else if (outcome.status === "cancelled") notify(t("canvas.linkImport.cancelledRegistered", { title }));
    else notify(t("canvas.linkImport.done", { title }));
  };

  const insertLibraryItems = async (items: LibraryItem[]) => {
    const client = creationClient(doc.id);
    let placed = 0;
    const issues: string[] = [];
    for (const item of items) {
      try {
        const blob = await itemBlob(item);
        const resource = itemToResource(item);
        // The backend identifies uploads by suffix, and library items made from
        // canvas nodes carry a bare title ("图片 1"), so complete the name.
        const name = withMediaSuffix(
          item.name,
          item.metadata?.mimeType || blob.type,
        );
        // The library blob must become a canvas-owned asset before a node
        // can reference it, so the copy survives independently of the library.
        const ref = await client.importBlob(blob, name, resource.kind);
        resource.assetId = ref.assetId;
        resource.src = await client.mediaUrl(ref.assetId);

        await importCanvasResource(resource);
        placed += 1;
      } catch (reason) {
        issues.push(
          t("canvas.workspace.toast.assetIssue", {
            name: item.name,
            reason: String(reason),
          }),
        );
      }
    }
    if (!placed)
      throw new Error(
        issues.join(t("canvas.workspace.list.separator")) ||
          t("canvas.workspace.error.noPlaceableAssets"),
      );
    if (issues.length)
      notify(
        t("canvas.workspace.toast.partialAssets", {
          items: issues.join(t("canvas.workspace.list.separator")),
        }),
      );
  };
  const importLibrarySubjects = async (items: LibraryItem[]) => {
    if (subjectLibraryBusy || switchPending.current)
      throw new Error(t("canvas.workspace.error.busy"));
    const projectId = historyRef.current.present.id;
    setSubjectLibraryBusy(true);
    try {
      if (
        !(await persistCurrentDocument(
          () => historyRef.current.present,
          persist,
        ))
      )
        throw new Error(t("canvas.workspace.error.subjectNotImported"));
      const copies = await copyLibrarySubjects(projectId, items);
      const current = historyRef.current.present;
      if (current.id !== projectId || switchPending.current)
        throw new Error(t("canvas.workspace.error.importNotApplied"));
      const operation = librarySubjectCommand(
        current,
        copies.map((copy) => ({
          title: copy.item.name,
          subject: copy.subject,
        })),
        center(),
        undefined,
        (subject, width) =>
          measureSubjectNodeHeight(
            subject,
            width,
            getComputedStyle(root.current!).fontFamily,
          ),
      );
      const next = applyCommand(current, operation);
      // Publish the complete subject only after its project transaction succeeds.
      if (!(await persist(next)))
        throw new Error(
          saveError.current || t("canvas.workspace.error.subjectImportUnsaved"),
        );
      if (historyRef.current.present.id !== projectId) return;
      change((latest) => mergeLibrarySubjectImport(latest, current, next));
      const previousIds = new Set(current.nodes.map((node) => node.id));
      setSelected(
        next.nodes
          .filter((node) => !previousIds.has(node.id))
          .map((node) => node.id),
      );
      notify(
        t("canvas.workspace.toast.subjectsImported", {
          count: copies.length,
        }),
      );
    } finally {
      setSubjectLibraryBusy(false);
    }
  };

  const confirmSubjectImport = async (choice: SubjectImportChoice) => {
    const intent = subjectImport;
    if (!intent || subjectLibraryBusy || switchPending.current)
      throw new Error(t("canvas.workspace.error.busy"));
    const assertTarget = () => {
      const current = historyRef.current.present;
      const { node, issue } = subjectImportSelection(current, [intent.nodeId]);
      if (
        current.id !== intent.projectId ||
        issue ||
        !node ||
        subjectTargetIdentity(node) !== intent.identity
      )
        throw new Error(issue || t("canvas.workspace.error.subjectTargetChanged"));
      return { current, node };
    };
    assertTarget();
    setSubjectLibraryBusy(true);
    try {
      if (
        !(await persistCurrentDocument(
          () => historyRef.current.present,
          persist,
        ))
      )
        throw new Error(t("canvas.workspace.error.saveCanvasFirst"));
      let source: import("../../providers/model").SubjectData;
      const complete =
        choice.tab === "subjects" ||
        (choice.tab === "canvas" && choice.item.kind === "subject");
      if (choice.tab === "subjects")
        source = (
          await copyLibrarySubjects(intent.projectId, [choice.item])
        )[0]!.subject;
      else {
        const copied =
          choice.tab === "assets"
            ? {
                resource: await copySubjectAsset(
                  intent.projectId,
                  choice.item,
                  intent.slot,
                ),
                subject: undefined,
              }
            : await copyCanvasSource(
                intent.projectId,
                intent.projectId,
                choice.item as CanvasSource,
                intent.slot,
              );
        const { node } = assertTarget();
        source = complete
          ? copied.subject!
          : subjectWithResource(
              node.data.subject,
              copied.resource,
              intent.slot,
            );
      }
      const { current, node } = assertTarget();
      const next = applyCommand(
        current,
        librarySubjectCommand(
          current,
          [{ title: node.data.title, subject: source }],
          center(),
          node.id,
          (subject, width) =>
            measureSubjectNodeHeight(
              subject,
              width,
              getComputedStyle(root.current!).fontFamily,
            ),
        ),
      );
      if (!(await persist(next)))
        throw new Error(saveError.current || t("canvas.workspace.error.subjectImportFailed"));
      if (historyRef.current.present.id === intent.projectId)
        change((latest) =>
          mergeLibrarySubjectImport(latest, current, next, node.id),
        );
      notify(t("canvas.workspace.toast.subjectImported"));
    } finally {
      setSubjectLibraryBusy(false);
    }
  };
  const importCanvasSource = async (
    originProjectId: string,
    source: CanvasSource,
  ) => {
    const projectId = historyRef.current.present.id;
    if (
      !(await persistCurrentDocument(() => historyRef.current.present, persist))
    )
      throw new Error(t("canvas.workspace.error.saveFirst"));
    // Rows of the open canvas come from the document, which carries no revision
    // until the server is asked; only copying needs one.
    const resolved =
      source.revision || originProjectId !== projectId
        ? source
        : ((await canvasSources(originProjectId, { fresh: true })).find(
            (entry) => entry.nodeId === source.nodeId,
          ) ?? source);
    const copied = await copyCanvasSource(
      projectId,
      originProjectId,
      resolved,
      "main",
      false,
    );
    if (historyRef.current.present.id !== projectId)
      throw new Error(t("canvas.workspace.error.projectSwitched"));
    if (copied.kind === "subject") {
      const current = historyRef.current.present;
      const next = applyCommand(
        current,
        librarySubjectCommand(
          current,
          [{ title: copied.title, subject: copied.subject }],
          center(),
          undefined,
          (subject, width) =>
            measureSubjectNodeHeight(
              subject,
              width,
              getComputedStyle(root.current!).fontFamily,
            ),
        ),
      );
      if (!(await persist(next)))
        throw new Error(saveError.current || t("canvas.workspace.error.importFailed"));
      change((latest) => mergeLibrarySubjectImport(latest, current, next));
    } else await importCanvasResource(copied.resource);
  };

  const backupLibrarySubject = async () => {
    const current = historyRef.current.present;
    const node =
      selectedRef.current.length === 1
        ? current.nodes.find((node) => node.id === selectedRef.current[0])
        : undefined;
    if (!node || node.type !== "subject" || !node.data.subject?.main?.src)
      throw new Error(t("canvas.workspace.error.selectSubjectNode"));
    if (subjectLibraryBusy || switchPending.current)
      throw new Error(t("canvas.workspace.error.busy"));
    setSubjectLibraryBusy(true);
    try {
      if (
        !(await persistCurrentDocument(
          () => historyRef.current.present,
          persist,
        ))
      )
        throw new Error(t("canvas.workspace.error.saveCanvasFirst"));
      if (historyRef.current.present.id !== current.id)
        throw new Error(t("canvas.workspace.error.reselectSubject"));
      await backUpLibrarySubject(current.id, node.id);
    } finally {
      setSubjectLibraryBusy(false);
    }
  };
  useEffect(() => {
    const input = fileInput.current;
    const result = resultInput.current;
    const cancelUpload = () => {
      uploadTarget.current = null;
    };
    input?.addEventListener("cancel", cancelUpload);
    const cancelResult = () => {
      resultBinding.current = null;
    };
    result?.addEventListener("cancel", cancelResult);
    return () => {
      input?.removeEventListener("cancel", cancelUpload);
      result?.removeEventListener("cancel", cancelResult);
    };
  }, []);
  /** Reference pickers connect what the policy allows and name what it refused. */
  const referenceEdges = (
    sources: readonly string[],
    target: string,
    added: readonly CanvasNode[] = [],
  ) => {
    const present = historyRef.current.present;
    const working = {
      nodes: [...present.nodes, ...(present.hiddenNodes ?? []), ...added],
      edges: [...present.edges],
    };
    const issues = new Set<string>();
    for (const source of sources) {
      const issue = referenceIssue(working, source, target);
      if (issue) issues.add(referenceIssueText(issue));
      else working.edges.push({ id: crypto.randomUUID(), source, target });
    }
    return {
      commands: working.edges
        .slice(present.edges.length)
        .map((edge): CanvasCommand => ({ type: "add-edge", edge })),
      issue: issues.size
        ? t("canvas.workspace.error.notConnectedAsReference", {
            items: [...issues].join(
              t("canvas.workspace.list.enumeration"),
            ),
          })
        : "",
    };
  };

  const removeSelected = () => {
    const ids = selectedRef.current;
    change((document) => deleteSelection(document, ids, selectedEdges));
    setSelected([]);
    setSelectedEdges([]);
    setMenu(null);
  };
  const captureMedia = (fragment: CanvasFragment) => {
    let fallbackBytes = 32 * 1024 * 1024;
    const projectId = historyRef.current.present.id;
    const client = creationClient(projectId);
    return captureClipboardMedia(projectId, fragment, {
      read: (src, mimeType) => client.originalMedia(src, mimeType),
      resolve: (src, assetId) => {
        // A just-imported node may show its upload before it records the asset.
        const asset = (assetId && client.snapshot.assets.find((asset) => asset.id === assetId))
          || client.assetForSource(src);
        if (!asset) return;
        const cacheBytes = asset.kind !== "video" && asset.kind !== "audio" &&
          asset.metadata.size <= fallbackBytes;
        if (cacheBytes) fallbackBytes -= asset.metadata.size;
        return { assetId: asset.id, fingerprint: asset.fingerprint, cacheBytes };
      },
    });
  };
  const writeSelection = (fragment: CanvasFragment, message: string, event?: ClipboardEvent) => {
    const id = crypto.randomUUID();
    const text = fragment.nodes.map((node) =>
      node.type === "text" ? (node.data.text ?? "") : node.data.title,
    ).filter(Boolean).join("\n");
    const formats = canvasClipboardFormats(id, text);
    try {
      const written = event ? writeClipboardEvent(event, formats) : writeClipboardFromMenu(formats);
      if (!written) {
        notify(t("canvas.workspace.toast.clipboardWriteFailed"));
        return false;
      }
    } catch {
      notify(t("canvas.workspace.toast.clipboardWriteFailed"));
      return false;
    }

    const entry = {
      id,
      fragment,
      media: captureMedia(fragment),
      installedAt: projectInstallVersion.current,
    };
    clipboard.current = entry;
    pasteOffset.current = { id, count: 0 };
    if (entry.media.blobs.size) notify(t("canvas.workspace.toast.preparingClipboard"));
    void writeSharedCanvasClipboard(entry).then(
      (written) => { if (written && clipboard.current === entry) notify(message); },
      () => {
        if (clipboard.current === entry) notify(t("canvas.workspace.toast.clipboardLocalOnly"));
      },
    );

    return true;
  };
  const copy = (event?: ClipboardEvent) => {
    if (!ready || switchPending.current) return;
    const fragment = copySelection(historyRef.current.present, selectedRef.current);
    if (fragment.nodes.length)
      writeSelection(fragment, t("canvas.workspace.toast.copied", { count: fragment.nodes.length }), event);
  };
  const cut = (event?: ClipboardEvent) => {
    if (readOnly || !ready || switchPending.current) return;
    const movable = selectedRef.current.filter((id) => !lockedIds.has(id));
    if (!movable.length) {
      notify(t("canvas.workspace.toast.selectEditable"));
      return;
    }
    const result = cutSelection(historyRef.current.present, movable);
    if (!result.fragment) {
      notify(t("canvas.workspace.toast.cutLocked"));
      return;
    }
    const { fragment } = result;
    if (!writeSelection(fragment, t("canvas.workspace.toast.cut", { count: fragment.nodes.length }), event)) return;
    change(() => result.document);
    setSelected([]);
    setMenu(null);
  };
  const duplicate = () => {
    if (readOnly || !ready || switchPending.current) return;
    const fragment = copySelection(historyRef.current.present, selectedRef.current);
    if (fragment.nodes.length) insertFragment(fragment, 40, "duplicate");
  };
  const pasteDestination = () => ({
    id: historyRef.current.present.id,
    installedAt: projectInstallVersion.current,
  });
  type PasteDestination = ReturnType<typeof pasteDestination>;
  const canPasteInto = ({ id, installedAt }: PasteDestination) =>
    mounted.current && !switchPending.current && projectInstallVersion.current === installedAt &&
    historyRef.current.present.id === id && getEditingState(id)?.mode !== "preview";
  const requirePasteDestination = (visit: PasteDestination) => {
    if (!canPasteInto(visit)) throw new DOMException("Clipboard destination changed", "AbortError");
  };
  const insertClipboardFragment = (fragment: CanvasFragment, id: string) => {
    const count = pasteOffset.current.id === id ? pasteOffset.current.count + 1 : 1;
    insertFragment(fragment, 40 * count);
    pasteOffset.current = { id, count };
  };
  const pasteClipboard = async (id: string, visit: PasteDestination) => {
    const projectId = visit.id;
    const local = clipboard.current?.id === id ? clipboard.current : null;
    if (local?.media.projectId === projectId && local.installedAt === visit.installedAt) {
      assertClipboardAssets(local.media);
      insertClipboardFragment(local.fragment, id);
      return true;
    }
    let entry: SharedCanvasClipboard | null = local;
    if (!entry) {
      if (receivedClipboard.current?.id !== id) {
        const pending = readSharedCanvasClipboard(id);
        receivedClipboard.current = { id, pending };
      }
      const reading = receivedClipboard.current;
      try {
        entry = await reading.pending;
      } finally {
        if (!entry && receivedClipboard.current === reading) receivedClipboard.current = null;
      }
    }
    if (!entry || !canPasteInto(visit)) return false;
    if (entry.media.projectId === projectId) assertClipboardAssets(entry.media);
    const prepared = await transferClipboardMedia(
      entry.fragment,
      entry.media,
      projectId,
      registerClipboardMedia(visit),
      async (source) => {
        requirePasteDestination(visit);
        const client = creationClient(projectId);
        const assetId = source.projectId === projectId
          ? client.snapshot.assets.find((asset) =>
              asset.id === source.assetId && asset.fingerprint === source.fingerprint,
            )?.id
          : (await client.copyAsset(source)).assetId;
        if (!assetId) throw new Error(t("errors.files.clipboardExpired"));
        return { assetId, src: assetSource(projectId, assetId) };
      },
    );
    if (canPasteInto(visit)) insertClipboardFragment(prepared, id);
    return true;
  };
  const assertClipboardAssets = ({ projectId, sources }: SharedCanvasClipboard["media"]) => {
    if (!sources.size) return;
    const assets = new Map(creationClient(projectId).snapshot.assets.map((asset) => [
      asset.id, asset.fingerprint,
    ]));
    if ([...sources.values()].some((source) => assets.get(source.assetId) !== source.fingerprint))
      throw new Error(t("errors.files.clipboardExpired"));
  };
  const registerClipboardMedia = (visit: PasteDestination): RegisterMedia => async (blob, title, kind, source) => {
    requirePasteDestination(visit);
    const projectId = visit.id;
    const client = creationClient(projectId);
    if (source?.projectId === projectId && client.snapshot.assets.some((asset) => (
      asset.id === source.assetId && asset.fingerprint === source.fingerprint
    ))) {
      return { assetId: source.assetId, src: await client.adoptMedia(source.assetId, blob) };
    }
    const upload = () => {
      requirePasteDestination(visit);
      return client.importBlob(blob, withMediaSuffix(title, blob.type), kind);
    };
    const ref = source && source.projectId !== projectId
      ? await client.copyAsset(source).catch(upload)
      : await upload();
    requirePasteDestination(visit);
    return { assetId: ref.assetId, src: await client.adoptMedia(ref.assetId, blob) };
  };
  const insertFragment = (
    fragment: CanvasFragment,
    distance: number,
    mode: "paste" | "duplicate" = "paste",
  ) => {
    const before = historyRef.current.present;
    const result = pasteFragment(before, fragment, { x: distance, y: distance }, mode);
    commitPaste(before, result.document, result.ids, mode);
  };
  const commitPaste = (
    before: typeof doc,
    after: typeof doc,
    ids: string[],
    mode: "paste" | "duplicate" = "paste",
  ) => {
    if (mode === "paste") flushSync(() => change(() => after));
    else change(() => after);
    void persist(before, false);
    void persist(after, false);
    setSelected(ids);
    setMenu(null);
    root.current?.focus({ preventScroll: true });
  };
  const group = () => {
    change((d) => groupSelection(d, selectedRef.current));
    setSelected([]);
    setMenu(null);
  };
  const ungroup = () => {
    change((d) => ungroupSelection(d, selectedRef.current));
    setSelected([]);
    setMenu(null);
  };
  const downloadNode = async (node: CanvasNode) => {
    try {
      if (node.data.src)
        downloadFile(
          ["image/heic", "image/heif"].includes(node.data.mimeType ?? "") || parseAssetSource(node.data.src)
            ? await creationClient(historyRef.current.present.id).originalMedia(node.data.src, node.data.mimeType)
            : node.data.src,
          downloadFilename(node.data.title, node.data.mimeType),
        );
      else if (node.type === "text")
        downloadFile(
          new Blob([node.data.text ?? ""], {
            type: "text/plain;charset=utf-8",
          }),
          downloadFilename(node.data.title, "text/plain"),
        );
      else notify(t("canvas.workspace.toast.noDownloadableAsset"));
    } catch (error) {
      notify(error instanceof Error ? error.message : t("canvas.workspace.toast.downloadFailed"));
    }
  };
  /** Downloads every asset and text in a group, as one ZIP when there are several. */
  const downloadGroup = async (group: CanvasNode) => {
    const document = historyRef.current.present;
    const members = groupDescendants(document.nodes, group.id).filter(
      (node) =>
        (node.data.src && node.data.assetState !== "missing") ||
        (node.type === "text" && node.data.text),
    );
    if (!members.length) {
      notify(t("canvas.workspace.toast.noDownloadableAsset"));
      return;
    }
    if (members.length === 1) {
      await downloadNode(members[0]!);
      return;
    }
    try {
      const used = new Set<string>();
      const entries = await Promise.all(
        members.map(async (node) => {
          let blob: Blob;
          if (node.data.src) {
            const source = ["image/heic", "image/heif"].includes(node.data.mimeType ?? "") || parseAssetSource(node.data.src)
              ? await creationClient(document.id).originalMedia(node.data.src, node.data.mimeType)
              : node.data.src;
            if (source instanceof Blob) blob = source;
            else {
              const response = await fetch(source);
              if (!response.ok) throw new Error(t("canvas.workspace.toast.downloadFailed"));
              blob = await response.blob();
            }
          } else
            blob = new Blob([node.data.text ?? ""], { type: "text/plain;charset=utf-8" });
          return { node, blob };
        }),
      );
      const zipEntries = await Promise.all(
        entries.map(async ({ node, blob }) => {
          const name = downloadFilename(
            node.data.title,
            node.data.src ? node.data.mimeType : "text/plain",
          ).replace(/[\\/]/g, "_");
          const dot = name.lastIndexOf(".");
          const [stem, extension] = dot > 0 ? [name.slice(0, dot), name.slice(dot)] : [name, ""];
          // Names differing only in case collide when extracted on macOS or Windows.
          let path = name;
          for (let index = 2; used.has(path.toLowerCase()); index++) path = `${stem} (${index})${extension}`;
          used.add(path.toLowerCase());
          return { path, data: new Uint8Array(await blob.arrayBuffer()) };
        }),
      );
      downloadFile(
        await createZip(zipEntries),
        `${(group.data.title || t("canvas.workspace.kind.group")).replace(/[\\/]/g, "_")}.zip`,
      );
    } catch (error) {
      notify(error instanceof Error ? error.message : t("canvas.workspace.toast.downloadFailed"));
    }
  };
  const exportDocument = async () => {
    try {
      const document = historyRef.current.present;
      const archive = await buildCanvasArchive(document, {
        read: (src, mimeType) => creationClient(document.id).originalMedia(src, mimeType),
      });
      downloadFile(archive.blob, archive.filename);
    } catch (error) {
      notify(errorMessage(error));
    }
  };
  /** Reads an archive and lands it as a new project. Throws so callers can classify. */
  const importCanvasArchive = async (archive: Blob) => {
    const contents = await readCanvasArchive(archive);
    const switched = await switchDocument(
      () => importWorkspaceDocument(contents.document),
      true,
      true,
    );
    return {
      title: contents.document.title,
      assets: contents.assets,
      switched,
    };
  };
  const importDocument = async (file: File) => {
    try {
      const result = await importCanvasArchive(file);
      if (result.switched)
        notify(
          t("canvas.workspace.toast.archiveImported", {
            title: result.title,
            count: result.assets,
          }),
        );
    } catch (error) {
      notify(errorMessage(error));
    }
  };
  const openFilePicker = (
    id: string | null = null,
    subjectSlot?: SubjectMediaSlot,
  ) => {
    const selected = historyRef.current.present.nodes.find(
      (node) => node.id === id,
    );
    const plan = uploadPickerPlan({
      hasTarget: Boolean(id),
      locked: Boolean(id && lockedIds.has(id)),
      generating: Boolean(id && generationByNode.has(id)),
      nodeType: selected?.type,
      hasSrc: Boolean(selected?.data.src),
      mediaRole: selected?.data.mediaRole,
      subjectSlot,
    });
    if (plan.blocked === "locked") {
      notify(t("canvas.workspace.toast.unlockFirst"));
      return;
    }
    if (plan.blocked === "generation-output") {
      notify(t("canvas.workspace.toast.generationNoReplace"));
      return;
    }
    if (plan.blocked === "generating") {
      notify(t("canvas.workspace.toast.nodeGenerating"));
      return;
    }
    uploadTarget.current = id;
    uploadSource.current = selected
      ? {
          projectId: historyRef.current.present.id,
          node: selected,
          subjectSlot,
        }
      : null;
    if (fileInput.current) {
      fileInput.current.multiple = plan.multiple;
      fileInput.current.accept = plan.accept;
    }
    fileInput.current?.click();
  };
  const importFiles = async (files: File[], point?: Point, waitForSave = false) => {
    const target = waitForSave ? null : uploadTarget.current;
    const expected = target ? uploadSource.current : null;
    uploadSource.current = null;
    uploadTarget.current = null;
    let refTarget = waitForSave ? null : referenceTarget.current;
    const importDocumentId = historyRef.current.present.id;
    referenceTarget.current = null;
    const controller = new AbortController();
    importAbort.current?.abort();
    importAbort.current = controller;
    try {
      if (target && files.length !== 1)
        throw new Error(t("canvas.workspace.error.replaceSingleFile"));
      if (
        target &&
        (!expected ||
          expected.projectId !== importDocumentId ||
          expected.node.id !== target)
      )
        throw new Error(t("canvas.workspace.error.uploadTargetChanged"));
      const nodes: CanvasNode[] = [];
      const commands: CanvasCommand[] = [];
      const origin = point ?? center();
      const { successes, failures } = await readImportBatch(
        files,
        async (file, signal) => {
          const validate = (kind: CanvasResource["kind"]) =>
            assertUpload(
              kind,
              !target
                ? "create"
                : expected!.node.type === "subject"
                  ? `subject-${expected!.subjectSlot ?? (kind === "audio" ? "voice" : "main")}`
                  : "replace",
              expected?.node.type,
            );
          validate(classifyImportFile(file).kind);
          let resource = await workspaceProjection(importDocumentId).importFile(file, signal);
          validate(resource.kind);
          if (expected?.node.type === "subject") {
            // Validate the slot before registering, then retain the canonical
            // project resource so a later projection cannot change its identity.
            subjectWithResource(
              expected.node.data.subject,
              resource,
              expected.subjectSlot,
            );
            if (!resource.assetId) {
              const ref = await creationClient(importDocumentId).importBlob(
                file,
                file.name,
                resource.kind,
              );
              resource = await workspaceProjection(importDocumentId).resource(ref);
              subjectWithResource(
                expected.node.data.subject,
                resource,
                expected.subjectSlot,
              );
            }
          }
          return resource;
        },
        controller.signal,
      );
      if (target && failures.length) throw new Error(failures[0]!.message);
      for (const { index: i, value: imported } of successes) {
        const resource =
          target && i === 0 && !imported.assetId && imported.kind !== "text" && files[i]
            ? await workspaceProjection(importDocumentId).resource(
                await creationClient(importDocumentId).importBlob(
                  files[i]!,
                  files[i]!.name,
                  imported.kind,
                  undefined,
                  undefined,
                  controller.signal,
                ),
              )
            : imported;
        const kind = resource.kind;
        const data = resourceNodeData(resource);
        if (target && i === 0) {
          const currentTarget = historyRef.current.present.nodes.find(
            (n) => n.id === target,
          );
          if (currentTarget?.type === "subject") {
            if (!["image", "video", "audio"].includes(resource.kind))
              throw new Error(t("canvas.workspace.error.subjectNeedsMedia"));
            commands.push({
              type: "update-node",
              id: target,
              patch: {
                data: {
                  subject: subjectWithResource(
                    currentTarget.data.subject,
                    resource,
                    expected?.subjectSlot,
                  ),
                },
              },
            });
            continue;
          }
          commands.push({
            type: "update-node",
            id: target,
            patch: { data },
          });
          continue;
        }
        const node = createNode(
          kind,
          { x: origin.x - 176 + i * 400, y: origin.y - 130 },
          data,
        );
        nodes.push(node);
      }
      if (controller.signal.aborted) return;
      if (target && expected) {
        const latest = historyRef.current.present.nodes.find(
          (node) => node.id === target,
        );
        if (
          !latest ||
          !uploadTargetUnchanged(latest, expected.node) ||
          lockedNodeIds(historyRef.current.present.nodes).has(target)
        )
          throw new Error(t("canvas.workspace.error.uploadNodeChanged"));
      }
      if (historyRef.current.present.id !== importDocumentId) {
        notify(t("canvas.workspace.toast.importCancelledSwitched"));
        return;
      }
      if (
        target &&
        !historyRef.current.present.nodes.some((n) => n.id === target)
      ) {
        notify(t("canvas.workspace.toast.importCancelledDeleted"));
        return;
      }
      if (
        refTarget &&
        !historyRef.current.present.nodes.some((n) => n.id === refTarget)
      )
        refTarget = null;
      if (nodes.length) commands.unshift({ type: "add-nodes", nodes });
      const linked = refTarget
        ? referenceEdges(
            nodes.map((node) => node.id),
            refTarget,
            nodes,
          )
        : { commands: [], issue: "" };
      commands.push(...linked.commands);
      if (commands.length) {
        const batch: CanvasCommand = { type: "batch", commands };
        if (waitForSave) await commitCanvasCommand(batch, t("canvas.workspace.error.importUnsaved"));
        else command(batch);
      }
      setSelected(
        importedNodeIds({
          targetId: target,
          referenceTargetId: refTarget,
          createdIds: nodes.map((n) => n.id),
        }),
      );
      const importSummary = failures.length
        ? `${t("canvas.workspace.toast.importedAssets", {
            count: successes.length,
          })}${t("canvas.workspace.toast.importFailures", {
            count: failures.length,
            items: failures
              .map((item) =>
                t("canvas.workspace.toast.assetIssue", {
                  name: item.name,
                  reason: item.message,
                }),
              )
              .join(t("canvas.workspace.list.separator")),
          })}`
        : t("canvas.workspace.toast.importedAssetsSaved", {
            count: successes.length,
          });
      if (waitForSave && !commands.length) throw new Error(importSummary);
      notify(`${importSummary}${linked.issue}`);
      return commands.length > 0;
    } catch (error) {
      if (waitForSave) throw error;
      if (!controller.signal.aborted)
        notify(error instanceof Error ? error.message : t("canvas.workspace.toast.assetImportFailed"));
    } finally {
      if (importAbort.current === controller) importAbort.current = null;
    }
  };
  const pasteContent = async (
    snapshot: CanvasClipboardSnapshot,
    visit: PasteDestination,
    point?: Point,
  ) => {
    if (!canPasteInto(visit)) return;
    const pastedId = canvasClipboardId(snapshot.html);
    const id = pastedId && (clipboard.current?.id === pastedId || sharedCanvasClipboardId() === pastedId)
      ? pastedId
      : undefined;
    if (id) {
      try {
        if (await pasteClipboard(id, visit)) return;
      } catch (error) {
        if (canPasteInto(visit))
          notify(t("canvas.workspace.toast.crossCanvasPasteFailed", { error: errorMessage(error) }));
        return;
      }
    }
    if (!canPasteInto(visit)) return;

    const importPastedFiles = (files: File[]) => {
      if (!canPasteInto(visit)) return;
      pasteOffset.current = { id: "", count: 0 };
      uploadTarget.current = null;
      referenceTarget.current = null;
      void importFiles(files, point);
    };
    if (snapshot.files.length) {
      importPastedFiles(snapshot.files);
      return;
    }
    const image = clipboardHtmlImage(snapshot.html);
    if (image) {
      try {
        const file = await loadClipboardImage(image, t("canvas.workspace.clipboard.imageName"));
        importPastedFiles([file]);
        return;
      } catch {
        if (!canPasteInto(visit)) return;
        if (!snapshot.text.trim()) {
          notify(t("canvas.workspace.toast.clipboardImageFailed"));
          return;
        }
      }
    }
    if (!snapshot.text.trim()) return;
    if (snapshot.text.length > MAX_CLIPBOARD_TEXT_BYTES ||
        new TextEncoder().encode(snapshot.text).byteLength > MAX_CLIPBOARD_TEXT_BYTES) {
      notify(t("canvas.workspace.toast.clipboardTextTooLong"));
      return;
    }
    const before = historyRef.current.present;
    const where = point ?? center();
    const node = createNode("text", { x: where.x - 150, y: where.y - 150 }, {
      title: nextNodeTitle(before, "text", t("canvasNodes.kind.text")),
      text: snapshot.text,
    });
    pasteOffset.current = { id: "", count: 0 };
    commitPaste(before, applyCommand(before, { type: "add-nodes", nodes: [node] }), [node.id]);
  };
  const paste = async (point?: Point) => {
    if (readOnly || !ready || switchPending.current) return;
    const visit = pasteDestination();
    let snapshot: CanvasClipboardSnapshot;
    try {
      snapshot = await readSystemClipboard(t("canvas.workspace.clipboard.imageName"));
    } catch {
      if (canPasteInto(visit))
        notify(t("canvas.workspace.toast.clipboardPasteShortcut", {
          shortcut: navigator.platform.includes("Mac") ? "⌘V" : "Ctrl+V",
        }));
      return;
    }
    await pasteContent(snapshot, visit, point);
  };

  useEffect(() => {
    const belongsToCanvas = (event: ClipboardEvent) => {
      if (!rt.canvasVisible || event.defaultPrevented || !ready || switchPending.current ||
          editing || preview || rt.activeAction || rt.rename || rt.settingsOpen || rt.help)
        return false;
      const active = document.activeElement;
      const target = event.target;
      const editor = "textarea,select,[contenteditable]:not([contenteditable=false]),[role=dialog]";
      if (active?.closest(`input,${editor}`) ||
          (target instanceof Element && target.closest(`input:not([type=file]),${editor}`)))
        return false;
      const isCanvasElement = (element: Element) =>
        element === root.current || Boolean(root.current?.contains(element) && element.closest(".react-flow"));
      if (!(active && isCanvasElement(active)) &&
          !(target instanceof Element && (target === document.body || isCanvasElement(target))))
        return false;
      const selection = document.getSelection();
      const anchor = selection?.anchorNode;
      const selectionElement = anchor instanceof Element ? anchor : anchor?.parentElement;
      return !selection || selection.isCollapsed || Boolean(selectionElement?.closest(".react-flow"));
    };
    const onCopy = (event: ClipboardEvent) => {
      if (belongsToCanvas(event)) copy(event);
    };
    const onCut = (event: ClipboardEvent) => {
      if (event.isTrusted && !readOnly && belongsToCanvas(event)) cut(event);
    };
    const onPaste = (event: ClipboardEvent) => {
      if (readOnly || !belongsToCanvas(event) || !event.clipboardData) return;
      const snapshot = snapshotClipboard(event.clipboardData);
      if (!snapshot.files.length && !snapshot.html && !snapshot.text.trim()) return;
      event.preventDefault();
      void pasteContent(snapshot, pasteDestination());
    };
    window.addEventListener("copy", onCopy);
    window.addEventListener("cut", onCut);
    window.addEventListener("paste", onPaste);
    return () => {
      window.removeEventListener("copy", onCopy);
      window.removeEventListener("cut", onCut);
      window.removeEventListener("paste", onPaste);
    };
  });
  rt.importCanvasResource = importCanvasResource;
  rt.insertLibraryItems = insertLibraryItems;
  rt.importLibrarySubjects = importLibrarySubjects;
  rt.confirmSubjectImport = confirmSubjectImport;
  rt.importCanvasSource = importCanvasSource;
  rt.backupLibrarySubject = backupLibrarySubject;
  rt.referenceEdges = referenceEdges;
  rt.removeSelected = removeSelected;
  rt.captureMedia = captureMedia;
  rt.copy = copy;
  rt.cut = cut;
  rt.paste = paste;
  rt.duplicate = duplicate;
  rt.insertFragment = insertFragment;
  rt.group = group;
  rt.ungroup = ungroup;
  rt.downloadNode = downloadNode;
  rt.downloadGroup = downloadGroup;
  rt.exportDocument = exportDocument;
  rt.importDocument = importDocument;
  rt.importCanvasArchive = importCanvasArchive;
  rt.openFilePicker = openFilePicker;
  rt.importFiles = importFiles;
  rt.importUrl = importUrl;
}
