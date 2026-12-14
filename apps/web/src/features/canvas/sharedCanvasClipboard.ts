import { tNow } from "../../i18n/messages.ts";
import type { ClipboardMedia } from "./clipboardMedia.ts";
import type { CanvasFragment } from "./operations.ts";

const DATABASE = "opendirector.canvasClipboard.v1";
const STORE = "clipboard";
const LATEST = "latest";

export interface SharedCanvasClipboard {
  id: string;
  fragment: CanvasFragment;
  media: ClipboardMedia;
}

interface StoredCanvasClipboard
  extends Pick<SharedCanvasClipboard, "id" | "fragment"> {
  projectId: ClipboardMedia["projectId"];
  sources: ClipboardMedia["sources"];
  blobs: Map<string, Blob | null>;
}

function withClipboardLock<T>(id: string, operation: () => Promise<T>): Promise<T> {
  return navigator.locks
    ? navigator.locks.request(`${DATABASE}.${id}`, operation)
    : operation();
}

async function accessClipboard<T>(
  mode: IDBTransactionMode,
  access: (store: IDBObjectStore) => IDBRequest<T> | undefined,
): Promise<T | undefined> {
  const database = await new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
  try {
    return await new Promise<T | undefined>((resolve, reject) => {
      const transaction = database.transaction(STORE, mode);
      const request = access(transaction.objectStore(STORE));
      transaction.oncomplete = () => resolve(request?.result);
      transaction.onabort = () => reject(transaction.error);
    });
  } finally {
    database.close();
  }
}

export function sharedCanvasClipboardId(): string | null {
  try {
    return localStorage.getItem(DATABASE);
  } catch {
    return null;
  }
}

export async function writeSharedCanvasClipboard({
  id,
  fragment,
  media,
}: SharedCanvasClipboard): Promise<boolean> {
  localStorage.setItem(DATABASE, id);
  return withClipboardLock(id, async () => {
    const blobs = await Promise.all(Array.from(
      media.blobs,
      async ([src, pending]): Promise<[string, Blob | null]> =>
        [src, await pending.catch(() => null)],
    ));
    const stored: StoredCanvasClipboard = {
      id,
      fragment,
      projectId: media.projectId,
      sources: media.sources,
      blobs: new Map(blobs),
    };
    const written = await accessClipboard("readwrite", (store) => {
      if (sharedCanvasClipboardId() === id) return store.put(stored, LATEST);
    });
    return written !== undefined;
  });
}

export async function readSharedCanvasClipboard(id: string): Promise<SharedCanvasClipboard | null> {
  return withClipboardLock(id, async () => {
    const stored = await accessClipboard<StoredCanvasClipboard | undefined>(
      "readonly",
      (store) => store.get(LATEST),
    );
    if (stored?.id !== id) return null;
    return {
      id: stored.id,
      fragment: stored.fragment,
      media: {
        projectId: stored.projectId,
        blobs: new Map(Array.from(stored.blobs, ([src, blob]) => {
          if (blob) return [src, Promise.resolve(blob)];
          const unavailable = Promise.reject(new Error(
            tNow("errors.files.clipboardRead"),
          ));
          void unavailable.catch(() => {});
          return [src, unavailable];
        })),
        sources: stored.sources,
        registered: new Map(),
      },
    };
  });
}
