/** Desktop lifecycle signals; business commands stay on the shared API. */
export interface DesktopBridge {
  videoPlayback?(project: string, asset: string, revision: number): Promise<string | undefined>;
  registerSession(id: string): void;
  setLocale(locale: "zh-CN" | "en-US"): void;
  showMore?(): void;
  updates?: DesktopUpdates;
  setExporting(active: boolean): void;
  onMigrationDone?(callback: () => void): () => void;
}

export interface UpdateSnapshot {
  installation?: "desktop" | "editable" | "pip" | "uv" | "source" | "unknown";
  upgradeMethod?: "download" | "source" | "pip" | "uv" | "manual";
  releaseUrl?: string;
  downloadUrl?: string | null;
  current: string;
  platform: string;
  latest: string | null;
  compatible: string | null;
  notes: string;
  status: "idle" | "available" | "current" | "pending";
  checking: boolean;
  error: "network" | "timeout" | "limited" | "server" | "invalid" | "storage" | null;
  lastSuccess: number | null;
  retryAt: number | null;
  automatic: boolean;
  canAutomate: boolean;
  badge: boolean;
  skipped: string | null;
}

export interface DesktopUpdates {
  snapshot(): Promise<UpdateSnapshot>;
  check(): Promise<UpdateSnapshot>;
  setAutomatic(enabled: boolean): Promise<UpdateSnapshot>;
  skip(version: string): Promise<UpdateSnapshot>;
  open(kind: "release" | "download", version: string): Promise<boolean>;
  open(kind: "releases"): Promise<boolean>;
  subscribe(listener: (snapshot: UpdateSnapshot) => void): () => void;
  onMenu?(listener: () => void): () => void;
}

declare global {
  interface Window { opendirectorDesktop?: DesktopBridge }
}

let exportsInProgress = 0;
export function desktopExportStarted(): () => void {
  exportsInProgress += 1;
  globalThis.window?.opendirectorDesktop?.setExporting(true);
  let finished = false;
  return () => {
    if (finished) return;
    finished = true;
    exportsInProgress -= 1;
    globalThis.window?.opendirectorDesktop?.setExporting(exportsInProgress > 0);
  };
}
