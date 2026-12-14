import type { ReferenceAsset } from "../features/assistant/chatReferenceContent.ts";
import { request } from "./api.ts";
import { creationPath } from "./creationClient.ts";

export async function loadReferenceCatalog(
  projectId: string,
  signal?: AbortSignal,
): Promise<ReferenceAsset[]> {
  return request(`${creationPath(projectId)}/reference-catalog`, { signal });
}

/** The most nodeId values one catalog read accepts (the server's limit). */
export const NODE_REFERENCE_BATCH = 64;

/** The media these canvas nodes own, checked by the server against their
 * recorded fingerprints. Much cheaper than the whole catalog, and read in the
 * foreground because the user is waiting on the reference they just chose.
 *
 * A large canvas selection is read in batches, preserving the input order. */
export async function loadNodeReferences(
  projectId: string,
  nodeIds: readonly string[],
  signal?: AbortSignal,
): Promise<ReferenceAsset[]> {
  const batches: string[][] = [];
  for (let start = 0; start < nodeIds.length; start += NODE_REFERENCE_BATCH)
    batches.push(nodeIds.slice(start, start + NODE_REFERENCE_BATCH));
  const pages = await Promise.all(
    batches.map((batch) =>
      request<ReferenceAsset[]>(
        `${creationPath(projectId)}/reference-catalog?${batch
          .map((id) => `nodeId=${encodeURIComponent(id)}`)
          .join("&")}`,
        { signal },
      ),
    ),
  );
  return pages.flat();
}
