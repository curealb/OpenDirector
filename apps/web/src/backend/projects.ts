import { getEditingState, installEditingState } from "./editSession.ts";
import {
  ApiError,
  errorMessage,
  headers,
  json,
  request,
  sessionId,
  setLeaseRecovery,
  storageRequest,
} from "./api.ts";
import { creationClient } from "./creationClient.ts";
import { tNow } from "../i18n/messages.ts";

/** Canvas documents use the stable identity of an existing filesystem project. */

const UUID =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export function backendProjectId(documentId: string) {
  if (UUID.test(documentId)) return documentId.toLowerCase();
  throw new ApiError(tNow("errors.backend.projectRequired"), 409, "invalid_project");
}

let active: string | null = null;
let opening: Promise<unknown> | null = null;
let pagehideInstalled = false;

function installPagehideRelease() {
  if (pagehideInstalled || typeof window === "undefined" || typeof window.addEventListener !== "function") return;
  pagehideInstalled = true;
  window.addEventListener("pagehide", () => {
    if (!active && !opening) return;
    try {
      void fetch(`/api/creation/sessions/${sessionId}`, {
        method: "DELETE",
        headers,
        keepalive: true,
      }).catch(() => {});
    } catch {}
  });
}

export const RENEWAL_TIMEOUT_MS = 10_000;

function renewLease(projectId: string) {
  return storageRequest(`/creation/sessions/${sessionId}`, {
    ...json("PUT", { projectId }),
    signal: AbortSignal.timeout(RENEWAL_TIMEOUT_MS),
  });
}

let recovering: { projectId: string; renewed: Promise<boolean> } | null = null;
setLeaseRecovery((projectId) => {
  if (active === projectId && getEditingState(projectId)) {
    installEditingState(projectId, { mode: "preview" });
    return Promise.resolve(false);
  }
  if (recovering?.projectId === projectId) return recovering.renewed;
  const renewed = serializeSessionChange(async () => {
    if (active !== projectId || getEditingState(projectId) !== undefined) return false;
    try {
      await renewLease(projectId);
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 409 && failure.code === "project_open_elsewhere") {
        installEditingState(projectId, { mode: "preview" });
      }
      return false;
    }
    return active === projectId;
  });
  const current = { projectId, renewed };
  recovering = current;
  void renewed
    .finally(() => {
      if (recovering === current) recovering = null;
    })
    .catch(() => {});
  return renewed;
});

function closeProjectSession() {
  return request(`/creation/sessions/${sessionId}`, { method: "DELETE" });
}

export function serializeSessionChange<T>(operation: () => Promise<T>): Promise<T> {
  const task = (opening ?? Promise.resolve()).catch(() => {}).then(operation);
  opening = task;
  return task.finally(() => {
    if (opening === task) opening = null;
  });
}

/** Previews use the visible project's lease; they must never reactivate an old
 * editor's project after a queued navigation or cancellation. */
export function requireActiveBackendProject(
  documentId: string,
  signal: AbortSignal,
) {
  const id = backendProjectId(documentId);
  return serializeSessionChange(async () => {
    signal.throwIfAborted();
    if (active !== id || getEditingState(id)?.mode === "preview")
      throw new DOMException(tNow("errors.backend.selectionAborted"), "AbortError");
    return id;
  });
}

/** Both creating and opening a project move the server's single session lease. */
function activateBackendProject<T>(
  documentId: string,
  activate: () => Promise<T>,
) {
  const id = backendProjectId(documentId);
  return serializeSessionChange(async () => {
    installPagehideRelease();
    const previous = active;
    const previousMode = previous ? getEditingState(previous) : undefined;
    const switching = previous && previous !== id;
    if (switching) {
      await closeProjectSession();
      active = null;
    }
    let value: T;
    try {
      value = await activate();
    } catch (failure) {
      if (switching && previousMode?.mode === "preview") active = previous;
      if (switching && previousMode?.mode !== "preview") {
        try {
          await openEditingProject(previous);
          creationClient(previous).restartSubscription();
          active = previous;
        } catch (restoreFailure) {
          throw new Error(
            tNow("errors.backend.openFailed", {
              error: errorMessage(failure),
              restore: errorMessage(restoreFailure),
            }),
          );
        }
      }
      throw failure;
    }
    active = id;
    if (previous !== id) creationClient(id).restartSubscription();
    if (previous && previous !== id) creationClient(previous).close();
    return value;
  });
}

function openEditingProject(projectId: string) {
  return request(`/creation/projects/${projectId}/open`, {
    method: "POST",
    headers: { "X-OpenDirector-Persistent": "true" },
  });
}

export function openBackendProject(documentId: string, _title: string) {
  const id = backendProjectId(documentId);
  return activateBackendProject(id, async () => {
    await openEditingProject(id);
    installEditingState(id, { mode: "edit" });
    return id;
  });
}

export function openBackendProjectCanvas<T>(
  documentId: string,
  read: () => Promise<T>,
) {
  const id = backendProjectId(documentId);
  return serializeSessionChange(async () => {
    installPagehideRelease();
    const previous = active;
    const previousMode = previous ? getEditingState(previous) : undefined;
    let value: T;
    try {
      value = await read();
    } catch (failure) {
      if (previous && previous !== id && previousMode?.mode === "preview") {
        await closeProjectSession();
        installEditingState(previous, previousMode);
      } else if (previous && previous !== id) {
        try {
          await openEditingProject(previous);
          creationClient(previous).restartSubscription();
        } catch (restoreFailure) {
          throw new Error(
            tNow("errors.backend.openFailed", {
              error: errorMessage(failure),
              restore: errorMessage(restoreFailure),
            }),
          );
        }
      }
      throw failure;
    }
    // The successful read already holds the lease for `id`.
    active = id;
    if (previous && previous !== id) creationClient(previous).close();
    return value;
  });
}

export function restoreReleasedProject(documentId: string) {
  const id = backendProjectId(documentId);
  return serializeSessionChange(async () => {
    if (active !== null) return;
    try {
      await openEditingProject(id);
      installEditingState(id, { mode: "edit" });
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) return;
      installEditingState(id, { mode: "preview" });
    }
    active = id;
    creationClient(id).restartSubscription();
  });
}

export function releaseBackendProject() {
  return serializeSessionChange(async () => {
    await closeProjectSession();
    if (active) creationClient(active).stopSubscription();
    active = null;
  });
}

/** The project this window currently leases, if any. */
export function activeBackendProjectId() {
  return active;
}
