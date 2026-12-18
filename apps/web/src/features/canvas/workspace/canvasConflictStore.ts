import type { CanvasDocument } from "../../providers/model.ts";
import { rebaseCanvasDocument, resolveNodeConflicts, type CanvasRebaseResult, type NodeConflictResolution } from "../../../backend/canvasRebase.ts";

export interface PendingCanvasRebase {
  projectId: string;
  rebased: CanvasRebaseResult;
  partial?: Promise<boolean>;
}

export async function checkConflictChoices(
  { rebased, partial }: PendingCanvasRebase,
  choices: Record<string, NodeConflictResolution>,
  latest: CanvasDocument,
) {
  const base = await partial ? rebased.merged : rebased.remote;
  return rebaseCanvasDocument(base, resolveNodeConflicts(rebased, choices), latest);
}

let pending: PendingCanvasRebase | null = null;
const listeners = new Set<() => void>();

export function getPendingRebase(): PendingCanvasRebase | null {
  return pending;
}

export function setPendingRebase(next: PendingCanvasRebase | null): void {
  pending = next;
  for (const listener of listeners) listener();
}

export function subscribePendingRebase(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
