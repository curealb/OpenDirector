import {
  fingerprintMatches,
  type ReferenceAsset,
} from "../features/assistant/chatReferenceContent.ts";
import {
  classifyImportFile,
  readEditorResource,
} from "../features/media-tools/editorMedia.ts";
import { assertReferenceSize, assertUpload } from "../features/library/uploadPolicy.ts";
import { CSV_MIME, XLSX_MIME, chatDocumentMaxBytes, chatDocumentFormat, chatDocumentSizeError } from "../features/library/chatDocuments.ts";
import { creationClient } from "./creationClient.ts";
import { tNow } from "../i18n/messages.ts";
import { fingerprint } from "./generation.ts";
import { loadReferenceCatalog } from "./referenceCatalog.ts";

export type ChooseReferenceSource = (
  matches: ReferenceAsset[],
  signal: AbortSignal,
) => Promise<ReferenceAsset>;
export interface ReferenceUploadOptions {
  allowChatDocuments?: boolean;
}
export async function uploadReferenceFile(
  projectId: string,
  file: File,
  signal: AbortSignal,
  choose: ChooseReferenceSource,
  options: ReferenceUploadOptions = {},
): Promise<ReferenceAsset> {
  const detected = classifyImportFile(file);
  const format = options.allowChatDocuments && chatDocumentFormat(file.name);
  const kind = format ? "file" : detected.kind;
  if (format) {
    if (file.size > chatDocumentMaxBytes(file.name))
      throw new Error(tNow(chatDocumentSizeError(file.name)));
  } else {
    assertUpload(kind, "reference");
    assertReferenceSize(kind, file.size);
    if (kind === "text" && !(await readEditorResource(file, signal)).text?.trim())
      throw new Error(tNow("errors.backend.blankReference"));
  }
  signal.throwIfAborted();
  const digest = await fingerprint(file);
  const matchesFile = (asset: ReferenceAsset) =>
    asset.available &&
    asset.kind === kind &&
    (!format || chatDocumentFormat(asset.name) === format) &&
    (format !== "csv" || asset.type === CSV_MIME) &&
    (format !== "xlsx" || asset.type === XLSX_MIME) &&
    fingerprintMatches(asset, digest);
  const matches = (await loadReferenceCatalog(projectId, signal)).filter(matchesFile);
  if (matches.length) {
    const selected =
      matches.length === 1 ? matches[0]! : await choose(matches, signal);
    signal.throwIfAborted();
    const latest = (await loadReferenceCatalog(projectId, signal)).find(
      (asset) =>
        asset.id === selected.id &&
        asset.nodeId === selected.nodeId &&
        asset.sourceRole === selected.sourceRole &&
        matchesFile(asset),
    );
    const blob = await creationClient(projectId).blob(selected.id);
    if (!latest || !fingerprintMatches(latest, await fingerprint(blob)))
      throw new Error(tNow("errors.backend.sourceChanged"));
    return latest;
  }
  {
    const client = creationClient(projectId);
    const ref = await client.importBlob(
      file,
      file.name.replace(/\.markdown$/i, ".md"),
      kind as "image" | "video" | "audio" | "text" | "file",
      undefined, undefined, signal,
      format ? "chat-document" : undefined,
    );
    signal.throwIfAborted();
    const asset = client.snapshot.assets.find(
      (asset) => asset.id === ref.assetId,
    )!;
    return {
      id: asset.id,
      name: asset.name,
      kind: asset.kind,
      type: asset.metadata.mimeType,
      size: asset.metadata.size,
      fingerprint: asset.fingerprint,
      available: true,
    };
  }
}
