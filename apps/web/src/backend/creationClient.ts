import type { AgentRuntime } from "./chat.ts";
import { installEditingState, parseEditingState } from "./editSession.ts";
import type {
  Asset,
  AssetRef,
  BatchPayloadInput,
  CanvasItem,
  CharacterWorkshopDocument,
  CommandInput,
  CommandReceipt,
  GenerationSpec,
  GenerationSubmitInput,
  Job,
  ObjectVersion,
  ProjectEvent,
  ProjectSnapshot,
  ViewState,
} from "../contracts/generated.ts";
import {
  ApiError,
  backgroundReads,
  headers,
  json,
  reloadedTab,
  request,
  responseError,
  storageRequest,
} from "./api.ts";
import { tNow } from "../i18n/messages.ts";
import { parseAssetSource } from "./assetSource.ts";
import { PriorityLimiter } from "./priorityLimiter.ts";
import { abortable, resilientRead, type ReadOptions } from "./resilientRead.ts";

export type CreationOperation = BatchPayloadInput["operations"][number];
type LiveJobActivity = { stage?: "queued" | "running"; confirmedAt?: number };
export interface VideoConversionTask {
  id: string;
  projectId: string;
  itemId: string;
  sourceAssetId: string;
  status: "queued" | "running" | "succeeded" | "failed";
  assetId: string | null;
  adopted: boolean;
  error: string | null;
  errorCode: string | null;
  createdAt: string;
  updatedAt: string;
}
export const objectVersion = (
  objectType: ObjectVersion["objectType"],
  object: { id: string; revision: number },
): ObjectVersion => ({ objectType, id: object.id, revision: object.revision });
export const assetReference = (asset: Asset): AssetRef => ({
  assetId: asset.id,
  revision: asset.revision,
  fingerprint: asset.fingerprint,
  kind: asset.kind,
});
export const creationPath = (id: string) => `/creation/projects/${id}`;

/** Leaves browser connections free for saves, opening a canvas and live events. */
export const MEDIA_PRIORITY = { action: 0, visible: 1 } as const;
type MediaReadOptions = ReadOptions & { priority?: number };
const viewClientId = (() => {
  try {
    const key = "opendirector.creation.viewClientId";
    let id = sessionStorage.getItem(key);
    if (!id) {
      id = crypto.randomUUID();
      sessionStorage.setItem(key, id);
    }
    return id;
  } catch {
    return crypto.randomUUID();
  }
})();

export function committedEventCursor(receipt?: CommandReceipt) {
  if (!receipt || (receipt.status !== "applied" && receipt.status !== "accepted") ||
      !receipt.changed?.length) return undefined;
  return receipt.eventCursor ?? undefined;
}

/** A confirmed rejection is distinct from an unknown delivery outcome. */
export class CreationCommandError extends Error {
  readonly receipt: CommandReceipt;
  constructor(receipt: CommandReceipt) {
    super(receipt.issues.map((issue) => issue.message).join("\n"));
    this.name = "CreationCommandError";
    this.receipt = receipt;
  }
}

type ReferenceEdgeEvidence = {
  referenceId: string;
  state: "used" | "pending" | "unknown" | "unavailable";
};

/** One server snapshot and one command queue per open project. No writable
 * business graph, browser result ownership or generation history is persisted. */
export class CreationClient {
  activeHarness: AgentRuntime | null = null;
  activeHarnessModel: string | null = null;
  snapshot!: ProjectSnapshot;
  referenceStates = new Map<
    string,
    "used" | "pending" | "unknown" | "unavailable"
  >();
  private assetEvents?: { first: number; last: number };
  coversCanvasSave(basis: number, committed: number) {
    if (this.snapshot.eventCursor !== committed || committed <= basis) return false;
    return committed === basis + 1 || (this.assetEvents?.last === committed - 1 &&
      this.assetEvents.first <= basis + 1);
  }
  private queue: Promise<unknown> = Promise.resolve();
  private historyRead?: {
    cursor: number;
    promise: Promise<{ commandId: string; state: "applied" | "undone"; source?: ProjectEvent["source"] }[]>;
  };
  private pendingRefresh = new Map<boolean, Promise<ProjectSnapshot>>();
  private listeners = new Set<(snapshot: ProjectSnapshot) => void>();
  private workshopReceipts = new Map<string, CharacterWorkshopDocument>();
  private subscription: AbortController | undefined;
  private textRead?: AbortController;
  private deferredTexts?: { cursor: number; contents?: Record<string, string> };
  private referenceCheck: AbortController | undefined;
  private media = new Map<string, Promise<string>>();
  private sourceAssets = new Map<string, string>();
  /** Bytes behind each object URL. The desktop CSP does not allow fetching blob URLs. */
  private mediaBytes = new Map<string, Blob>();
  private readonly mediaReader = backgroundReads;
  private mediaReads = new Map<
    string,
    { controller: AbortController; waiting: number; retained: boolean }
  >();
  private unavailableMedia = new Set<string>();
  private mediaListeners = new Set<() => void>();
  private text = new Map<string, Promise<string>>();
  private readonly submitLanes = new PriorityLimiter(2);
  private readonly controlLanes = new PriorityLimiter(2);
  private readonly activity = new Set<(source: "external" | "agent") => void>();

  listenExternalActivity(listener: (source: "external" | "agent") => void) {
    this.activity.add(listener);
    return () => this.activity.delete(listener);
  }
  private deliveries = new Map<string, Record<string, unknown>>();
  private viewState: ViewState | undefined;
  private viewPersisted = false;
  private viewRead: Promise<ViewState> | undefined;
  private lastEditingState?: { mode: "edit" | "preview" };
  private editSessionListeners = new Set<(state: { mode: "edit" | "preview" }) => void>();
  private assistantRunsListeners = new Set<(runs: unknown) => void>();
  private livePhases = new Map<string, string>();
  private jobPhaseListeners = new Set<(jobId: string, phase: string | null) => void>();
  private liveActivities = new Map<string, LiveJobActivity>();
  private jobActivityListeners = new Set<(jobId: string, activity: LiveJobActivity | null) => void>();
  private liveRevision = 0;
  readonly id: string;
  generationRevision() {
    return this.liveRevision;
  }
  private resetLiveOverlay() {
    const phases = [...this.livePhases.keys()];
    const activities = [...this.liveActivities.keys()];
    if (!phases.length && !activities.length) return;
    this.livePhases.clear();
    this.liveActivities.clear();
    this.liveRevision += 1;
    for (const id of phases) {
      for (const listener of this.jobPhaseListeners) listener(id, null);
    }
    for (const id of activities) {
      for (const listener of this.jobActivityListeners) listener(id, null);
    }
  }
  private replaceLiveOverlay(
    phases: Record<string, string | null>,
    activities: Record<string, LiveJobActivity | null>,
  ) {
    const nextPhases = new Map(
      Object.entries(phases).filter(([, phase]) => phase !== null),
    ) as Map<string, string>;
    const nextActivities = new Map(
      Object.entries(activities).filter(
        ([, activity]) => activity !== null && activity !== undefined,
      ),
    ) as Map<string, LiveJobActivity>;
    const oldPhases = [...this.livePhases.keys()];
    const oldActivities = [...this.liveActivities.keys()];
    this.livePhases = nextPhases;
    this.liveActivities = nextActivities;
    this.liveRevision += 1;
    for (const id of oldPhases) {
      if (!nextPhases.has(id)) {
        for (const listener of this.jobPhaseListeners) listener(id, null);
      }
    }
    for (const [id, phase] of nextPhases) {
      for (const listener of this.jobPhaseListeners) listener(id, phase);
    }
    for (const id of oldActivities) {
      if (!nextActivities.has(id)) {
        for (const listener of this.jobActivityListeners) listener(id, null);
      }
    }
    for (const [id, activity] of nextActivities) {
      for (const listener of this.jobActivityListeners) listener(id, activity);
    }
  }
  listenEditSession(listener: (state: { mode: "edit" | "preview" }) => void) {
    this.editSessionListeners.add(listener);
    if (this.lastEditingState) listener(this.lastEditingState);
    return () => {
      this.editSessionListeners.delete(listener);
    };
  }
  listenAssistantRuns(listener: (runs: unknown) => void) {
    this.assistantRunsListeners.add(listener);
    return () => {
      this.assistantRunsListeners.delete(listener);
    };
  }
  generationSnapshot() {
    const snapshot = this.snapshot;
    if (!snapshot) return snapshot;
    const hasOverlay = this.livePhases.size > 0 || this.liveActivities.size > 0;
    const hasSnapshotLive = snapshot.jobs.some(
      (job) => job.liveStage !== undefined || job.liveConfirmedAt !== undefined,
    );
    if (!hasOverlay && !hasSnapshotLive) return snapshot;
    const jobs = snapshot.jobs.map((job) => {
      const {
        liveStage: _liveStage,
        liveConfirmedAt: _liveConfirmedAt,
        ...base
      } = job;
      let next: Job = base;
      if (job.status !== "running") return next;
      const phase = this.livePhases.get(job.id);
      if (phase === "download" || phase === "save")
        next = { ...next, phase } satisfies Job;
      const activity = this.liveActivities.get(job.id);
      if (activity) {
        if (activity.stage)
          next = { ...next, liveStage: activity.stage } satisfies Job;
        if (typeof activity.confirmedAt === "number")
          next = { ...next, liveConfirmedAt: activity.confirmedAt } satisfies Job;
      }
      return next;
    });
    return { ...snapshot, jobs };
  }
  listenJobPhase(listener: (jobId: string, phase: string | null) => void) {
    this.jobPhaseListeners.add(listener);
    return () => {
      this.jobPhaseListeners.delete(listener);
    };
  }
  listenJobActivity(
    listener: (jobId: string, activity: LiveJobActivity | null) => void,
  ) {
    this.jobActivityListeners.add(listener);
    return () => {
      this.jobActivityListeners.delete(listener);
    };
  }
  constructor(id: string) {
    this.id = id;
    // This is a transport outbox, not a second job store. A page reload must
    // retain the original command ID when a paid submission's reply is lost.
    try {
      const pending: [string, Record<string, unknown>][] = JSON.parse(
        sessionStorage.getItem(this.deliveryKey()) ?? "[]",
      );
      for (const [intent, body] of pending)
        if (
          body.type === "generation.submit" &&
          body.projectId === id &&
          typeof body.commandId === "string"
        )
          this.deliveries.set(intent, body);
    } catch {
      /* Memory still handles retries when session storage is unavailable. */
    }
  }
  private deliveryKey() {
    return `opendirector.creation.deliveries:${this.id}`;
  }
  private saveDeliveries() {
    try {
      const pending = [...this.deliveries].filter(
        ([, body]) => body.type === "generation.submit",
      );
      if (pending.length)
        sessionStorage.setItem(this.deliveryKey(), JSON.stringify(pending));
      else sessionStorage.removeItem(this.deliveryKey());
    } catch {
      /* Transport state is never required for reading project facts. */
    }
  }
  async open() {
    // The view belongs to this project and browser tab across switches.
    this.historyRead = undefined;
    this.textRead?.abort();
    this.referenceCheck?.abort();
    this.referenceStates = new Map();
    let canvas:
      | {
          snapshot: ProjectSnapshot;
          edges: ReferenceEdgeEvidence[];
          referenceChecksDeferred?: boolean;
          texts?: Record<string, string>;
          textsDeferred?: boolean;
          view?: ViewState | null;
        }
      | undefined;
    for (let attempt = 0; ; attempt++) {
      try {
        const opened = await request<
          | ProjectSnapshot
          | {
              snapshot: ProjectSnapshot;
              edges: ReferenceEdgeEvidence[];
              referenceChecksDeferred?: boolean;
              texts?: Record<string, string>;
          textsDeferred?: boolean;
          view?: ViewState | null;
              editing?: unknown;
            }
        >(`${creationPath(this.id)}/open-canvas`, {
          method: "POST",
          priority: "high",
          headers: {
            "X-OpenDirector-Allow-Preview": "true",
            "X-OpenDirector-Defer-Texts": "true",
            "X-OpenDirector-View-Client": viewClientId,
            "X-OpenDirector-Defer-Reference-Checks": "true",
          },
        });
        // The open-canvas response carries the one authoritative snapshot plus
        // the reference evidence the canvas draws; a bare snapshot response is
        // still accepted for compatibility and falls back to a canvas read.
        // Listeners re-project during install and read referenceStates, so the
        // map is installed first, the same order as refresh().
        if ("editing" in opened)
          installEditingState(this.id, parseEditingState(opened.editing));
        else
          installEditingState(this.id, { mode: "edit" });
        canvas = "snapshot" in opened ? opened : undefined;
        if (canvas)
          this.referenceStates = new Map(
            canvas.edges.map((edge) => [edge.referenceId, edge.state]),
          );
        // Text is part of what the structure shows, so projecting it never
        // waits for a separate read per node.
        for (const [assetId, text] of Object.entries(canvas?.texts ?? {}))
          this.text.set(assetId, Promise.resolve(text));
        if (canvas && "view" in canvas) {
          if (!this.viewState) this.installView(canvas.view ?? undefined);
        } else {
          void this.view().catch(() => {});
        }
        this.deferredTexts = canvas?.textsDeferred ? { cursor: canvas.snapshot.eventCursor } : undefined;
        this.install(canvas ? canvas.snapshot : (opened as ProjectSnapshot));
        break;
      } catch (error) {
        // A storage lock timeout is retried. After a reload, the old page's
        // keepalive release can also arrive just after this first open, so a
        // reloaded tab briefly waits for its own lease too. A fresh window
        // refused by another live window (`project_open_elsewhere`) fails at once.
        if (
          attempt >= 7 ||
          !(error instanceof ApiError) ||
          error.status !== 409 ||
          (error.code !== "storage_busy" &&
            !(reloadedTab && error.code === "project_open_elsewhere"))
        )
          throw error;
        await new Promise((resolve) =>
          setTimeout(resolve, 100 * (attempt + 1)),
        );
      }
    }
    if (!canvas) await this.refresh();
    if (canvas?.textsDeferred) this.readDeferredTexts();
    if (canvas?.referenceChecksDeferred) this.checkReferences(canvas.snapshot);
    this.subscribe();
    return this.snapshot;
  }
  install(snapshot: ProjectSnapshot) {
    if (snapshot.project.id !== this.id)
      throw new Error(tNow("errors.backend.snapshotMismatch"));
    if (this.snapshot && snapshot.eventCursor < this.snapshot.eventCursor)
      return;
    const changed = this.snapshot && this.snapshot.eventCursor !== snapshot.eventCursor;
    this.snapshot = snapshot;
    if (changed && this.deferredTexts && !this.deferredTexts.contents) this.readDeferredTexts();
    for (const [id, receipt] of this.workshopReceipts) {
      const current = snapshot.editorDocuments.find((doc) => doc.id === id);
      if (current && current.revision >= receipt.revision)
        this.workshopReceipts.delete(id);
    }
    for (const listener of this.listeners) listener(snapshot);
  }
  projectedText(assetId: string) {
    if (!this.deferredTexts) return;
    const { contents } = this.deferredTexts;
    if (!contents) return { state: "loading" as const };
    const text = contents[assetId];
    if (text === undefined)
      return this.deferredTexts.cursor === this.snapshot.eventCursor ? { state: "missing" as const } : undefined;
    return { state: "ready" as const, text };
  }
  private readDeferredTexts() {
    const pending = this.deferredTexts;
    if (!pending || pending.contents) return;
    this.textRead?.abort();
    const controller = new AbortController();
    this.textRead = controller;
    const cursor = this.snapshot.eventCursor;
    void storageRequest<{ cursor: number; texts: Record<string, string> }>(
      `${creationPath(this.id)}/canvas-texts?cursor=${cursor}`,
      { signal: controller.signal },
    ).then((result) => {
      if (controller.signal.aborted || this.deferredTexts !== pending) return;
      if (result.cursor !== cursor || this.snapshot.eventCursor !== cursor) return;
      pending.cursor = cursor;
      pending.contents = result.texts;
      for (const [id, text] of Object.entries(result.texts))
        this.text.set(id, Promise.resolve(text));
      for (const listener of this.mediaListeners) listener();
    }).catch(() => {
      if (controller.signal.aborted || this.deferredTexts !== pending) return;
      pending.contents = {};
      for (const listener of this.mediaListeners) listener();
    });
  }
  private checkReferences(snapshot: ProjectSnapshot) {
    this.referenceCheck?.abort();
    const controller = new AbortController();
    this.referenceCheck = controller;
    const cursor = snapshot.eventCursor;
    const timer = setTimeout(() => {
      void storageRequest<{ cursor: number; edges: ReferenceEdgeEvidence[] }>(
        `${creationPath(this.id)}/reference-evidence?cursor=${cursor}`,
        { signal: controller.signal },
      ).then((result) => {
        if (controller.signal.aborted || this.snapshot !== snapshot || result.cursor !== cursor)
          return;
        this.referenceStates = new Map(
          result.edges.map((edge) => [edge.referenceId, edge.state]),
        );
        this.install(snapshot);
      }).catch(() => {
        // A later refresh can recover evidence independently of opening.
      });
    }, 500);
    controller.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });
  }
  workshopDocument(nodeId: string) {
    const item = this.snapshot?.canvasItems.find((value) => value.id === nodeId);
    if (item?.binding.role !== "editor") return undefined;
    const id = item.binding.objectRef.id;
    const document = this.snapshot.editorDocuments.find((value) => value.id === id);
    return this.workshopReceipts.get(id) ??
      (document?.kind === "character_workshop" ? document : undefined);
  }
  rememberWorkshop(document: CharacterWorkshopDocument) {
    const current = this.workshopReceipts.get(document.id) ??
      this.snapshot?.editorDocuments.find((value) => value.id === document.id);
    if (!current || document.revision > current.revision)
      this.workshopReceipts.set(document.id, document);
  }
  async refresh(minimumCursor?: number, deferReferenceChecks = false): Promise<ProjectSnapshot> {
    if (minimumCursor !== undefined && this.snapshot?.eventCursor >= minimumCursor)
      return this.snapshot;
    const inFlight = this.pendingRefresh.get(deferReferenceChecks);
    if (inFlight) {
      const snapshot = await inFlight;
      if (minimumCursor === undefined || snapshot.eventCursor >= minimumCursor)
        return snapshot;
      return this.refresh(minimumCursor, deferReferenceChecks);
    }
    const pending = deferReferenceChecks ? this.readSnapshotForVersion() : this.readProjection();
    this.pendingRefresh.set(deferReferenceChecks, pending);
    try {
      return await pending;
    } finally {
      if (this.pendingRefresh.get(deferReferenceChecks) === pending) this.pendingRefresh.delete(deferReferenceChecks);
    }
  }
  private async readSnapshotForVersion() {
    const snapshot = await storageRequest<ProjectSnapshot>(creationPath(this.id));
    if (!this.snapshot || snapshot.eventCursor > this.snapshot.eventCursor) {
      const previous = this.snapshot && referenceKeys(this.snapshot);
      this.referenceStates = new Map([...referenceKeys(snapshot)].map(([id, key]) => [
        id, previous?.get(id) === key ? this.referenceStates.get(id) ?? "unknown" : "unknown",
      ]));
      this.install(snapshot);
      if ([...this.referenceStates.values()].includes("unknown")) this.checkReferences(snapshot);
    }
    return this.snapshot;
  }
  private async readProjection() {
    const projection = await storageRequest<{
      snapshot: ProjectSnapshot;
      edges: ReferenceEdgeEvidence[];
    }>(`${creationPath(this.id)}/canvas`);
    if (
      !this.snapshot ||
      projection.snapshot.eventCursor >= this.snapshot.eventCursor
    ) {
      this.referenceStates = new Map(
        projection.edges.map((edge) => [edge.referenceId, edge.state]),
      );
      this.install(projection.snapshot);
    }
    return this.snapshot;
  }
  listen(listener: (snapshot: ProjectSnapshot) => void) {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }
  async command<T extends CommandInput["type"]>(
    type: T,
    payload: Extract<CommandInput, { type: T }>["payload"],
    versions: readonly ObjectVersion[] = [],
    expectedPreview?: string,
    commandId?: string,
    importedFrom?: "generated" | "edited",
  ) {
    const perform = this.prepareCommand(type, payload, versions, expectedPreview, commandId, importedFrom);
    if (type === "job.cancel" || type === "job.recover") return perform();
    return this.enqueue(perform);
  }
  private enqueue<T>(perform: () => Promise<T>) {
    const pending = this.queue.then(perform, perform);
    this.queue = pending;
    return pending;
  }
  private prepareCommand(
    type: CommandInput["type"],
    payload: CommandInput["payload"],
    versions: readonly ObjectVersion[] = [],
    expectedPreview?: string,
    commandId?: string,
    importedFrom?: "generated" | "edited",
    executionSlot?: number,
  ) {
    const intent =
      type === "generation.submit"
        ? (() => {
            const p = payload as GenerationSubmitInput;
            if (p.sourceDraftJobId) return `${type}:${p.specId}:draft:${p.sourceDraftJobId}`;
            const slot = executionSlot === undefined ? "" : ":" + executionSlot;
            return p.batchId || p.adoptionPolicy || slot
              ? `${type}:${p.specId}:${p.batchId ?? ""}:${p.adoptionPolicy ?? ""}${slot}`
              : `${type}:${p.specId}`;
          })()
        : JSON.stringify({ type, payload });
    // Archive provenance is delivered as a header, not a payload field: the
    // backend only accepts it on asset.import from a trusted entrypoint.
    const extra: Record<string, string> = importedFrom
      ? { "X-Canvas-Import": importedFrom }
      : {};
    if (type === "generation.submit" || type === "pipeline.start" || type === "pipeline.retry") {
      extra["X-OpenDirector-Harness"] = this.activeHarness ?? (type === "generation.submit" ? "default" : "pending");
      if (this.activeHarness === "codex" || this.activeHarness === "claude") {
        payload = { ...payload, harnessModelId: this.activeHarnessModel ?? undefined };
      }
    }
    const body = (!commandId && this.deliveries.get(intent)) || {
      commandId: commandId ?? crypto.randomUUID(),
      projectId: this.id,
      type,
      payload,
      expectedVersions: versions,
      ...(expectedPreview ? { expectedPreview } : {}),
    };
    this.deliveries.set(intent, body);
    this.saveDeliveries();
    const clearDelivery = () => {
      if (this.deliveries.get(intent) === body) this.deliveries.delete(intent);
      this.saveDeliveries();
    };
    const confirmation = type === "generation.submit" ? (payload as GenerationSubmitInput).confirmedUnknownJobId : undefined;
    const perform = async () => {
      let receipt: CommandReceipt;
      try {
        receipt = await storageRequest<CommandReceipt>(
          confirmation ? `${creationPath(this.id)}/jobs/${confirmation}/confirm-finalization` : `${creationPath(this.id)}/commands`,
          json("POST", body, extra),
        );
      } catch (error) {
        // A lost HTTP response is not permission to mint another paid request.
        try {
          receipt = await storageRequest<CommandReceipt>(
            `${creationPath(this.id)}/receipts/${body.commandId}`,
          );
        } catch {
          if (
            error instanceof ApiError &&
            ([400, 401, 403, 413, 422].includes(error.status ?? 0) ||
              (error.status === 409 && error.code !== "storage_busy"))
          ) {
            clearDelivery();
          }
          throw error;
        }
      }
      if (receipt.status === "rejected") {
        // A definitive rejection created no job. Retire it before a
        // failed refresh or reload can replay it as the next submission.
        clearDelivery();
        await this.refresh().catch(() => {});
        throw new CreationCommandError(receipt);
      }
      const cursor = committedEventCursor(receipt);
      if ((type === "asset.writeText" || type === "asset.import") && cursor != null &&
          receipt.changed.every((change) => change.objectType === "asset")) {
        const previous = this.assetEvents;
        if (!previous || cursor > previous.last)
          this.assetEvents = { first: previous?.last === cursor - 1 ? previous.first : cursor, last: cursor };
      }
      await this.refresh(receipt.eventCursor ?? undefined,
        receipt.eventCursor != null && deferredCommands.has(type));
      clearDelivery();
      return receipt;
    };
    return perform;
  }
  batch(operations: CreationOperation[], versions: readonly ObjectVersion[]) {
    return operations.length
      ? this.command("creation.batch", { operations }, versions)
      : Promise.resolve(undefined);
  }
  stopSubscription() {
    this.subscription?.abort();
    this.resetLiveOverlay();
  }
  restartSubscription() {
    if (this.snapshot && this.subscription) this.subscribe();
  }
  private subscribe() {
    this.lastEditingState = undefined;
    this.subscription?.abort();
    this.resetLiveOverlay();
    const controller = new AbortController();
    this.subscription = controller;
    void (async () => {
      while (!controller.signal.aborted) {
        const attempt = new AbortController();
        try {
          const response = await fetch(
            `/api${creationPath(this.id)}/subscribe?after=${this.snapshot.eventCursor}&protocol=2`,
            { headers, signal: AbortSignal.any([controller.signal, attempt.signal]) },
          );
          if (!response.ok || !response.body)
            throw new Error(tNow("errors.backend.subscribeFailed"));
          const reader = response.body
            .pipeThrough(new TextDecoderStream())
            .getReader();
          let buffer = "";
          for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += value;
            let newline: number;
            while ((newline = buffer.indexOf("\n")) >= 0) {
              if (controller.signal.aborted) return;
              const line = buffer.slice(0, newline);
              buffer = buffer.slice(newline + 1);
              if (!line.trim()) continue;
              const raw = JSON.parse(line) as Record<string, unknown>;
              if (typeof raw.type === "string" && "data" in raw) {
                if (raw.projectId !== this.id)
                  throw new Error(tNow("errors.backend.eventMismatch"));
                await this.handleProtocolFrame(raw.type, raw.data);
                continue;
              }
              await this.handleProjectEvent(raw as unknown as ProjectEvent);
            }
          }
        } catch {
          attempt.abort();
          if (controller.signal.aborted) return;
          this.resetLiveOverlay();
          // Cursor rejection/server replacement falls back to an authoritative
          // snapshot; an interrupted stream resumes from that snapshot's cursor.
          await this.refreshSubscription().catch(() => {});
        }
        if (controller.signal.aborted) return;
        this.resetLiveOverlay();
        await new Promise<void>((resolve) => {
          const finish = () => {
            clearTimeout(timer);
            controller.signal.removeEventListener("abort", finish);
            resolve();
          };
          const timer = setTimeout(finish, 1000);
          controller.signal.addEventListener("abort", finish, { once: true });
        });
      }
    })();
  }
  private refreshSubscription(cursor?: number, commandId?: ProjectEvent["commandId"]) {
    const deferReferences = [...this.deliveries.values()].some(
      (command) => deferredCommands.has(String(command.type)) &&
        (commandId === undefined || command.commandId === commandId),
    );
    return this.refresh(cursor, deferReferences);
  }
  private async handleProjectEvent(event: ProjectEvent) {
    if (event.projectId !== this.id) throw new Error(tNow("errors.backend.eventMismatch"));
    if (event.cursor > this.snapshot.eventCursor)
      await this.refreshSubscription(event.cursor, event.commandId);
    if (event.source === "external" || event.source === "agent")
      for (const listener of this.activity) listener(event.source);
  }
  private async handleProtocolFrame(type: string, data: unknown) {
    switch (type) {
      case "project_event":
        await this.handleProjectEvent(data as ProjectEvent);
        break;
      case "bootstrap": {
        const payload = data as {
          eventCursor?: number;
          editSession?: { mode: "edit" | "preview" } | null;
          assistantRuns?: unknown;
          jobPhases?: Record<string, string | null>;
          jobActivity?: Record<string, LiveJobActivity | null>;
        };
        if (payload.editSession) {
          this.lastEditingState = parseEditingState(payload.editSession);
          for (const listener of this.editSessionListeners) listener(this.lastEditingState);
        }
        if (payload.assistantRuns !== undefined) {
          for (const listener of this.assistantRunsListeners) listener(payload.assistantRuns);
        }
        this.replaceLiveOverlay(
          payload.jobPhases ?? {},
          payload.jobActivity ?? {},
        );
        if (typeof payload.eventCursor === "number" && payload.eventCursor > this.snapshot.eventCursor) {
          await this.refreshSubscription(payload.eventCursor);
        }
        break;
      }
      case "edit_session":
        this.lastEditingState = parseEditingState(data);
        for (const listener of this.editSessionListeners) listener(this.lastEditingState);
        break;
      case "assistant_runs":
        for (const listener of this.assistantRunsListeners) listener(data);
        break;
      case "job_phase": {
        const payload = data as { jobId: string; phase: string | null };
        if (payload.phase === null) this.livePhases.delete(payload.jobId);
        else this.livePhases.set(payload.jobId, payload.phase);
        this.liveRevision += 1;
        for (const listener of this.jobPhaseListeners) listener(payload.jobId, payload.phase);
        break;
      }
      case "job_activity": {
        const payload = data as {
          jobId: string;
          activity: LiveJobActivity | null;
        };
        if (payload.activity === null) this.liveActivities.delete(payload.jobId);
        else this.liveActivities.set(payload.jobId, payload.activity);
        this.liveRevision += 1;
        for (const listener of this.jobActivityListeners)
          listener(payload.jobId, payload.activity);
        break;
      }
      case "project_deleted":
        this.stopSubscription();
        break;
      default:
        break;
    }
  }
  async blob(
    assetId: string,
    options: MediaReadOptions & { browserImage?: boolean; readKey?: string } = {},
  ) {
    const mime = this.snapshot?.assets.find((asset) => asset.id === assetId)
      ?.metadata.mimeType;
    const representation =
      options.browserImage && (mime === "image/heic" || mime === "image/heif")
        ? "browser-image"
        : "content";
    const read = () => resilientRead(
          async (signal) => {
            const response = await fetch(
              `/api${creationPath(this.id)}/assets/${assetId}/${representation}`,
              { headers, signal, priority: options.priority === MEDIA_PRIORITY.visible ? "low" : "auto" },
            );
            if (!response.ok) throw await responseError(response);
            return response.blob();
          },
          { timeoutMs: 120_000, attempts: 3, ...options },
        );
    return this.mediaReader.run(
      read,
      {
        priority: options.priority ?? MEDIA_PRIORITY.action,
        key: options.readKey,
        signal: options.signal,
      },
    );
  }
  mediaUrl(assetId: string, options: MediaReadOptions = {}) {
    options.signal?.throwIfAborted();
    const priority = options.priority ?? MEDIA_PRIORITY.action;
    let pending = this.media.get(assetId);
    if (pending) this.mediaReader.prioritize(assetId, priority);
    else {
      const read = {
        controller: new AbortController(),
        waiting: 0,
        retained: false,
      };
      this.mediaReads.set(assetId, read);
      const started: Promise<string> = this.blob(assetId, {
        ...options,
        priority,
        readKey: assetId,
        signal: read.controller.signal,
        browserImage: true,
      })
        .then((blob) => {
          const url = URL.createObjectURL(blob);
          this.sourceAssets.set(url, assetId);
          this.mediaBytes.set(assetId, blob);
          if (this.mediaReads.get(assetId) === read)
            this.mediaReads.delete(assetId);
          this.markMedia(assetId, true);
          return url;
        })
        .catch((error) => {
          if (this.mediaReads.get(assetId) === read)
            this.mediaReads.delete(assetId);
          if (this.media.get(assetId) === started) this.media.delete(assetId);
          // Nobody needing this read any more says nothing about the file.
          if (!read.controller.signal.aborted) this.markMedia(assetId, false);
          throw error;
        });
      pending = started;
      this.media.set(assetId, started);
    }
    this.holdMediaRead(
      assetId,
      pending,
      priority === MEDIA_PRIORITY.visible ? options.signal : undefined,
    );
    return abortable(pending, options.signal);
  }
  /** Only on-screen display can abandon a shared read, once every such consumer
   * has left. Other callers keep it, so cancelling one history consumer never
   * aborts the media another consumer is about to use. */
  private holdMediaRead(
    assetId: string,
    pending: Promise<string>,
    signal?: AbortSignal,
  ) {
    const read = this.mediaReads.get(assetId);
    if (!read) return;
    if (!signal) {
      read.retained = true;
      return;
    }
    read.waiting += 1;
    const release = () => {
      read.waiting -= 1;
      if (read.waiting || read.retained || this.mediaReads.get(assetId) !== read)
        return;
      this.mediaReads.delete(assetId);
      if (this.media.get(assetId) === pending) this.media.delete(assetId);
      read.controller.abort(signal.reason);
    };
    signal.addEventListener("abort", release, { once: true });
    const settled = () => signal.removeEventListener("abort", release);
    pending.then(settled, settled);
  }
  private markMedia(assetId: string, available: boolean) {
    if (available === !this.unavailableMedia.has(assetId)) return;
    if (available) this.unavailableMedia.delete(assetId);
    else this.unavailableMedia.add(assetId);
    for (const listener of this.mediaListeners) listener();
  }
  /** Whether the last read of this asset's media failed. */
  mediaUnavailable(assetId: string) {
    return this.unavailableMedia.has(assetId);
  }
  listenMedia(listener: () => void) {
    this.mediaListeners.add(listener);
    return () => {
      this.mediaListeners.delete(listener);
    };
  }
  thumbnailUrl(assetId: string, signal?: AbortSignal, kind: "image" | "video" | "canvas" = "image") {
    signal?.throwIfAborted();
    const rendition = kind === "canvas" ? "canvas-thumbnail" : kind === "video" ? "preview" : "thumbnail";
    const key = `${rendition}:${assetId}`;
    let pending = this.media.get(key);
    if (!pending) {
      const read = { controller: new AbortController(), waiting: 0, retained: false };
      this.mediaReads.set(key, read);
      const started = this.mediaReader.run(
        () =>
          resilientRead(
            async (signal) => {
              const response = await fetch(
                `/api${creationPath(this.id)}/assets/${assetId}/${rendition}`,
                { headers, signal },
              );
              if (!response.ok) throw await responseError(response);
              return URL.createObjectURL(await response.blob());
            },
            { timeoutMs: 120_000, attempts: 3, signal: read.controller.signal },
          ),
        { priority: MEDIA_PRIORITY.visible + 1, signal: read.controller.signal },
      ).catch((error) => {
        if (this.media.get(key) === started) this.media.delete(key);
        throw error;
      }).finally(() => {
        if (this.mediaReads.get(key) === read) this.mediaReads.delete(key);
      });
      this.media.set(key, started);
      pending = started;
    }
    this.holdMediaRead(key, pending, signal);
    return abortable(pending, signal);
  }
  textContent(assetId: string) {
    let pending = this.text.get(assetId);
    if (!pending) {
      pending = this.blob(assetId)
        .then((blob) => blob.text())
        .catch((error) => {
          this.text.delete(assetId);
          throw error;
        });
      this.text.set(assetId, pending);
    }
    return pending;
  }
  rememberSource(src: string, assetId: string) {
    this.sourceAssets.set(src, assetId);
  }
  assetForSource(src: string) {
    const source = parseAssetSource(src);
    const id =
      source?.projectId === this.id
        ? source.assetId
        : this.sourceAssets.get(src);
    return this.snapshot.assets.find((asset) => asset.id === id);
  }
  startVideoCompatibility(itemId: string) {
    return storageRequest<VideoConversionTask>(
      `${creationPath(this.id)}/items/${itemId}/video-compatibility`,
      { method: "POST" },
    );
  }
  listVideoCompatibility(itemId?: string) {
    const query = itemId ? `?item_id=${encodeURIComponent(itemId)}` : "";
    return storageRequest<VideoConversionTask[]>(
      `${creationPath(this.id)}/video-compatibility${query}`,
    );
  }
  getVideoCompatibility(taskId: string) {
    return storageRequest<VideoConversionTask>(
      `${creationPath(this.id)}/video-compatibility/${taskId}`,
    );
  }
  async originalMedia(
    src: string,
    mimeType?: string,
    signal?: AbortSignal,
  ): Promise<Blob> {
    const source = parseAssetSource(src);
    if (source && source.projectId !== this.id)
      return creationClient(source.projectId).originalMedia(src, mimeType, signal);
    const asset = this.assetForSource(src);
    if (asset && ["image/heic", "image/heif"].includes(asset.metadata.mimeType))
      return this.blob(asset.id, { signal });
    if (["image/heic", "image/heif"].includes(mimeType ?? ""))
      throw new Error(tNow("errors.archive.readMedia"));
    if (source) {
      // A saved asset that is not on screen is read without retaining a preview.
      if (!this.media.has(source.assetId))
        return this.blob(source.assetId, { signal });
      await this.mediaUrl(source.assetId, { signal });
      return (
        this.mediaBytes.get(source.assetId) ??
        this.blob(source.assetId, { signal })
      );
    }
    const response = await fetch(src, { signal });
    if (!response.ok) throw new Error(tNow("errors.archive.readMedia"));
    return response.blob();
  }
  async importBlob(
    blob: Blob,
    name: string,
    kind: Asset["kind"],
    handle: string = crypto.randomUUID(),
    importedFrom?: "generated" | "edited",
    signal?: AbortSignal,
    purpose?: "chat-document",
  ) {
    signal?.throwIfAborted();
    const path = `${creationPath(this.id)}/uploads/${handle}`;
    try {
      // Through request(): an upload after a long local render can meet a
      // lease that lapsed while the page was busy; it is renewed and resent.
      await request(path, {
        method: "PUT",
        headers: {
          "X-Asset-Name": encodeURIComponent(name),
          "X-Asset-Kind": kind,
          ...(purpose === "chat-document" && { "X-Chat-Document": "true" }),
        },
        body: blob,
        signal,
      });
      signal?.throwIfAborted();
    } catch (error) {
      if (signal?.aborted) {
        // A cancelled client may race a completed staging write.
        await storageRequest(path, { method: "DELETE" }).catch(() => undefined);
      }
      throw error;
    }
    return this.registerUpload(handle, name, kind, importedFrom);
  }
  /** Copies another project's asset on the server; no bytes pass through the page. */
  async copyAsset(
    source: { projectId: string; assetId: string; fingerprint?: string },
    handle: string = crypto.randomUUID(),
  ) {
    const info = await storageRequest<{ name: string; kind: Asset["kind"] }>(
      `${creationPath(this.id)}/uploads/${handle}/copy`,
      json("PUT", source),
    );
    return this.registerUpload(handle, info.name, info.kind);
  }
  async importUrl(url: string, handle: string = crypto.randomUUID(), signal?: AbortSignal) {
    const path = `${creationPath(this.id)}/uploads/${handle}`;
    try {
      const info = await request<{ name: string; kind: Asset["kind"] }>(
        `${path}/url`,
        { ...json("PUT", { url }), signal },
      );
      signal?.throwIfAborted();
      return await this.registerUpload(handle, info.name, info.kind);
    } catch (error) {
      if (signal?.aborted)
        await storageRequest(path, { method: "DELETE" }).catch(() => undefined);
      throw error;
    }
  }
  async stageMotionRender(
    jobId: string,
    name: string,
    handle: string = crypto.randomUUID(),
  ) {
    const info = await storageRequest<{ name: string; kind: Asset["kind"] }>(
      `/creation/motion/render-jobs/${encodeURIComponent(jobId)}/stage-upload`,
      json("POST", {
        projectId: this.id,
        handle,
        name,
      }),
    );
    return this.registerUpload(handle, info.name || name, info.kind || "video");
  }
  private async registerUpload(
    handle: string,
    name: string,
    kind: Asset["kind"],
    importedFrom?: "generated" | "edited",
  ) {
    const receipt = await this.command(
      "asset.import",
      {
        uploadHandle: handle,
        name,
        expectedKind: kind,
      },
      [],
      undefined,
      undefined,
      importedFrom,
    );
    const asset = this.snapshot.assets.find((asset) =>
      receipt.changed.some(
        (v) => v.objectType === "asset" && v.id === asset.id,
      ),
    );
    if (!asset) throw new Error(tNow("errors.backend.assetIdentity"));
    return assetReference(asset);
  }
  /** Previews an asset from bytes the page already holds instead of reading them back. */
  adoptMedia(assetId: string, blob: Blob) {
    if (blob.type === "image/heic" || blob.type === "image/heif")
      return this.mediaUrl(assetId);
    let pending = this.media.get(assetId);
    if (!pending) {
      const url = URL.createObjectURL(blob);
      this.sourceAssets.set(url, assetId);
      pending = Promise.resolve(url);
      this.media.set(assetId, pending);
    }
    return pending;
  }
  async writeText(name: string, text: string, previous?: AssetRef) {
    const receipt = await this.command(
      "asset.writeText",
      {
        name: name.replace(/\.(?:md|txt)$/i, "") + ".md",
        text,
        previousAsset: previous,
      },
      previous
        ? [
            objectVersion(
              "asset",
              this.snapshot.assets.find((a) => a.id === previous.assetId)!,
            ),
          ]
        : [],
    );
    return assetReference(
      this.snapshot.assets.find((a) =>
        receipt.changed.some((v) => v.objectType === "asset" && v.id === a.id),
      )!,
    );
  }
  async control(jobId: string, action: "cancel" | "recover") {
    return this.controlLanes.run(async () => {
      if (!this.snapshot?.jobs.some((j) => j.id === jobId)) await this.refresh();
      const original = this.snapshot.jobs.find((j) => j.id === jobId);
      if (!original) throw new Error(tNow("errors.backend.taskMissing"));
      for (let attempt = 0; ; attempt++) {
        const job = this.snapshot.jobs.find((j) => j.id === jobId);
        if (!job || job.inputFingerprint !== original.inputFingerprint)
          throw new Error(tNow("errors.backend.taskBasisChanged"));
        try {
          return await this.command(
            action === "cancel" ? "job.cancel" : "job.recover",
            { jobId },
            [objectVersion("job", job)],
          );
        } catch (error) {
          if (
            action !== "cancel" ||
            attempt >= 2 ||
            !(error instanceof CreationCommandError) ||
            !error.receipt.issues.length ||
            error.receipt.issues.some(
              (issue) => issue.code !== "revision_conflict",
            )
          )
            throw error;
          await this.refresh();
        }
      }
    });
  }
  async selectResult(specId: string, resultId: string) {
    const spec = this.snapshot.generationSpecs.find((s) => s.id === specId)!;
    return this.command("result.select", { specId, resultId }, [
      objectVersion("generation_spec", spec),
      ...this.snapshot.canvasItems
        .filter((item) => itemSpec(this.snapshot, item)?.id === specId)
        .map((item) => objectVersion("canvas_item", item)),
    ]);
  }
  async finalizeDraft(sourceDraftJobId: string, confirmedUnknownJobId?: string) {
    await this.refresh();
    const source = this.snapshot.jobs.find((job) => job.id === sourceDraftJobId);
    if (!source) throw new Error(tNow("canvas.workspace.error.originalTaskMissing"));
    const spec = this.snapshot.generationSpecs.find((s) => s.id === source.inputSnapshot.spec.id);
    if (!spec) throw new Error(tNow("errors.backend.noGenerationConfig"));
    const owners = this.snapshot.canvasItems.filter((item) => itemSpec(this.snapshot, item)?.id === spec.id);
    const origin = owners.find((item) => item.id === source.originItemId) ?? owners[0];
    return this.command(
      "generation.submit",
      {
        specId: spec.id,
        expectedSpecRevision: spec.revision,
        originItemId: origin?.id,
        sourceDraftJobId,
        confirmedUnknownJobId,
        adoptionPolicy: "candidate_only",
      },
      [
        objectVersion("generation_spec", spec),
        ...(origin ? [objectVersion("canvas_item", origin)] : []),
      ],
    );
  }
  async submit(
    itemId: string,
    policy: "if_current" | "candidate_only" = "if_current",
    batchId?: string,
    signal?: AbortSignal,
    executionSlot?: number,
    batchCount?: number,
  ) {
    const basis = this.snapshot;
    return this.submitLanes.run(
      () => {
        signal?.throwIfAborted();
        return this.submitCurrent(basis, itemId, policy, batchId, signal, executionSlot, batchCount);
      },
      { signal },
    );
  }
  private async submitCurrent(
    basis: ProjectSnapshot,
    itemId: string,
    policy: "if_current" | "candidate_only",
    batchId?: string,
    signal?: AbortSignal,
    executionSlot?: number,
    batchCount?: number,
  ) {
    let item = basis?.canvasItems.find((i) => i.id === itemId);
    let specId =
      item && ("draftSpec" in item.binding || item.binding.role === "generation")
        ? item.binding.role === "generation"
          ? item.binding.objectRef.id
          : item.binding.draftSpec?.id
        : undefined;
    let spec = specId
      ? basis?.generationSpecs.find((s) => s.id === specId)
      : undefined;
    if (!item || !spec) {
      basis = await this.refresh();
      signal?.throwIfAborted();
      item = basis.canvasItems.find((i) => i.id === itemId);
      if (
        !item ||
        !("draftSpec" in item.binding || item.binding.role === "generation")
      )
        throw new Error(tNow("errors.backend.noGenerationConfig"));
      specId =
        item.binding.role === "generation"
          ? item.binding.objectRef.id
          : item.binding.draftSpec?.id;
      spec = basis.generationSpecs.find((s) => s.id === specId);
      if (!spec) throw new Error(tNow("errors.backend.noGenerationConfig"));
    }
    const versions = new Map<string, ObjectVersion>();
    const add = (version: ObjectVersion) => versions.set(version.objectType + version.id, version);
    add(objectVersion("generation_spec", spec));
    add(objectVersion("canvas_item", item));
    for (const ref of basis.references) {
      if (!ref.active || ref.targetSpecId !== spec.id || ref.binding !== "follow_current") continue;
      add(objectVersion("reference", ref));
      const source = basis.canvasItems.find((candidate) => candidate.id === ref.source.id);
      if (!source) continue;
      add(objectVersion("canvas_item", source));
      const upstream = itemSpec(basis, source);
      if (upstream) add(objectVersion("generation_spec", upstream));
      const asset = currentAsset(basis, source);
      if (asset) add(objectVersion("asset", asset));
    }
    return this.prepareCommand(
      "generation.submit",
      {
        specId: spec.id,
        expectedSpecRevision: spec.revision,
        originItemId: item.id,
        adoptionPolicy: policy,
        batchId,
        batchCount,
        showAdditionalResult: spec.kind !== "video" && policy === "candidate_only",
      },
      [...versions.values()],
      undefined, undefined, undefined, executionSlot,
    )();
  }
  history(signal?: AbortSignal) {
    const cursor = this.snapshot.eventCursor;
    if (this.historyRead?.cursor === cursor) return this.historyRead.promise;
    const promise = storageRequest<
      { commandId: string; state: "applied" | "undone"; source?: ProjectEvent["source"] }[]
    >(`${creationPath(this.id)}/history`, { signal }).catch((error) => {
      if (this.historyRead?.promise === promise) this.historyRead = undefined;
      throw error;
    });
    this.historyRead = { cursor, promise };
    return promise;
  }
  undo(redo = false) {
    // Resolve the target and versions inside the same queue as writes. Two
    // rapid undo gestures must not both choose the same pre-write history.
    return this.enqueue(async () => {
      // Replay only needs object versions and the cursor. The full canvas
      // projection also checks media and model readiness for every node.
      const latest = await storageRequest<ProjectSnapshot>(creationPath(this.id));
      if (!this.snapshot || latest.eventCursor > this.snapshot.eventCursor)
        this.install(latest);
      const entries = await this.history();
      const entry = entries.find(
        (item) => item.state === (redo ? "undone" : "applied"),
      );
      if (!entry) return;
      const snapshot = this.snapshot;
      const versions = [
        ...snapshot.canvasItems.map((o) => objectVersion("canvas_item", o)),
        ...snapshot.generationSpecs.map((o) =>
          objectVersion("generation_spec", o),
        ),
        ...snapshot.references.map((o) => objectVersion("reference", o)),
        ...snapshot.editorDocuments.map((o) =>
          objectVersion("editor_document", o),
        ),
        ...snapshot.results.map((o) => objectVersion("result", o)),
      ];
      await this.prepareCommand(
        redo ? "history.redo" : "history.undo",
        { targetCommandId: entry.commandId },
        versions,
      )();
    });
  }
  hasPersistedView() {
    return this.viewPersisted;
  }
  /** Read the saved viewport once; concurrent readers share the same request. */
  private loadViewState() {
    if (!this.viewRead) {
      const path = `${creationPath(this.id)}/views/${viewClientId}`;
      const pending = storageRequest<ViewState | undefined>(path).then(
        (stored) => {
          return this.installView(stored);
        },
      );
      this.viewRead = pending;
      const settle = () => {
        if (this.viewRead === pending) this.viewRead = undefined;
      };
      // Success leaves viewState in place; failures retry on the next read.
      void pending.then(settle, settle);
    }
    return this.viewRead;
  }
  private installView(stored?: ViewState) {
    this.viewPersisted = stored !== undefined;
    this.viewState = stored ?? {
      projectId: this.id,
      clientId: viewClientId,
      viewport: { x: 0, y: 0, zoom: 1 },
      selectedItemIds: [],
      activeEditorId: null,
      playheads: [],
      generationCounts: {},
    };
    return this.viewState;
  }
  async view(value?: Partial<ViewState>) {
    const path = `${creationPath(this.id)}/views/${viewClientId}`;
    if (!this.viewState) await this.loadViewState();
    if (value) {
      this.viewState = await storageRequest<ViewState>(
        path,
        json("PUT", {
          ...this.viewState,
          ...value,
          projectId: this.id,
          clientId: viewClientId,
        }),
      );
      this.viewPersisted = true;
    }
    return this.viewState!;
  }
  pauseDisplayReads() {
    this.referenceCheck?.abort();
    this.textRead?.abort();
    this.stopSubscription();
    for (const read of this.mediaReads.values()) {
      if (!read.retained) read.controller.abort();
    }
  }
  resumeDisplayReads() {
    if (this.snapshot) {
      this.subscribe();
      this.readDeferredTexts();
      if ([...this.referenceStates.values()].includes("unknown")) this.checkReferences(this.snapshot);
    }
  }
  close() {
    this.stopSubscription();
    this.subscription = undefined;
    this.textRead?.abort();
    this.deferredTexts = undefined;
    this.referenceCheck?.abort();
    for (const read of this.mediaReads.values()) read.controller.abort();
    this.mediaReads.clear();
    this.workshopReceipts.clear();
    for (const pending of this.media.values())
      void pending.then(URL.revokeObjectURL, () => {});
    this.media.clear();
    this.mediaBytes.clear();
    this.unavailableMedia.clear();
    this.sourceAssets.clear();
    this.text.clear();
  }
}

const clients = new Map<string, CreationClient>();
export const creationClient = (id: string) => {
  let client = clients.get(id);
  if (!client) {
    client = new CreationClient(id);
    clients.set(id, client);
  }
  return client;
};

/** The browser URL for a media field. Inline and object URLs are returned as is. */
export async function resolveMediaSource(src: string, signal?: AbortSignal) {
  const source = parseAssetSource(src);
  return source
    ? creationClient(source.projectId).mediaUrl(source.assetId, { signal })
    : src;
}

/** Reads a media field. A saved asset is read through its project, and an
 * object URL is read immediately, before its owner can revoke it. */
export function fetchMediaSource(
  src: string,
  init?: RequestInit & { signal?: AbortSignal },
): Promise<Response> {
  const source = parseAssetSource(src);
  return source
    ? creationClient(source.projectId)
        .originalMedia(src, undefined, init?.signal)
        .then(
          (blob) =>
            new Response(blob, { headers: { "Content-Type": blob.type } }),
        )
    : fetch(src, init);
}

const deferredCommands = new Set([
  "canvas.applyVersion", "canvas.exportVersion", "generation.submit", "job.cancel", "job.recover",
]);

function referenceKeys(snapshot: ProjectSnapshot) {
  const specs = new Map(snapshot.generationSpecs.map((spec) => [spec.id, spec]));
  const items = new Map(snapshot.canvasItems.map((item) => [item.id, item]));
  const jobs = new Map<string, string[]>();
  for (const job of snapshot.jobs) {
    const id = job.inputSnapshot?.spec?.id;
    if (!id) continue;
    if (!jobs.has(id)) jobs.set(id, []);
    jobs.get(id)!.push(job.id + job.revision);
  }
  const keys = new Map<string, string>();
  for (const ref of snapshot.references) {
    if (!ref.active) continue;
    const source = ref.binding === "follow_current" ? items.get(ref.source.id) : undefined;
    const binding = source?.binding;
    const spec = binding?.role === "generation" ? specs.get(binding.objectRef.id) : undefined;
    keys.set(ref.id, JSON.stringify([
      ref.revision, source?.revision, binding, spec?.revision, spec?.currentResultId,
      specs.get(ref.targetSpecId)?.revision, jobs.get(ref.targetSpecId),
    ]));
  }
  return keys;
}

export function currentAsset(
  snapshot: ProjectSnapshot,
  item: CanvasItem,
): Asset | undefined {
  const assetId = displayedAssetId(item, (specId) => {
    const spec = snapshot.generationSpecs.find((s) => s.id === specId);
    const result = snapshot.results.find((r) => r.id === spec?.currentResultId);
    return result?.asset.assetId;
  });
  return assetId ? snapshot.assets.find((a) => a.id === assetId) : undefined;
}

/** Resolve the asset actually displayed, including an explicit material override. */
export function displayedAssetId(
  item: CanvasItem,
  adoptedAssetId: (specId: string) => string | undefined,
): string | undefined {
  const binding = item.binding;
  if (binding.role === "material") return binding.objectRef.assetId;
  if (binding.role === "generation")
    return binding.materialOverride?.assetId ?? adoptedAssetId(binding.objectRef.id);
}
export function visibleItems(snapshot: ProjectSnapshot) {
  const items = new Map(snapshot.canvasItems.map((item) => [item.id, item]));
  const states = new Map<string, boolean>();
  for (const item of snapshot.canvasItems) {
    const chain: CanvasItem[] = [];
    let current: CanvasItem | undefined = item;
    while (current && !states.has(current.id)) {
      chain.push(current);
      current = current.parentId ? items.get(current.parentId) : undefined;
    }
    let visible = current ? states.get(current.id)! : true;
    for (const member of chain.reverse()) {
      visible = visible && member.visible;
      states.set(member.id, visible);
    }
  }
  return new Set(
    [...states].filter(([, visible]) => visible).map(([id]) => id),
  );
}
export function itemSpec(
  snapshot: ProjectSnapshot,
  item: CanvasItem,
): GenerationSpec | undefined {
  const binding = item.binding;
  const id =
    binding.role === "generation"
      ? binding.objectRef.id
      : binding.role === "empty"
        ? binding.draftSpec?.id
        : undefined;
  return snapshot.generationSpecs.find((s) => s.id === id);
}
export function jobItem(snapshot: ProjectSnapshot, job: Job) {
  return snapshot.canvasItems.find((i) => i.id === job.originItemId);
}
