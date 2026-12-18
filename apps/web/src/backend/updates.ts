import type { DesktopUpdates, UpdateSnapshot } from "../desktop.ts";
import { json, request } from "./api.ts";

const releases = "https://github.com/ThinkFlowLab/OpenDirector/releases";
const stable = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;

function target(snapshot: UpdateSnapshot | undefined, kind: string, version?: string) {
  if (kind === "releases") return releases;
  if (!snapshot || !version || !stable.test(version)) return;
  if (kind === "release" && version === snapshot.latest &&
      snapshot.releaseUrl === `${releases}/tag/v${version}`) return snapshot.releaseUrl;
  if (kind !== "download" || snapshot.installation !== "desktop" || snapshot.upgradeMethod !== "download" ||
      snapshot.status !== "available" || version !== snapshot.compatible) return;
  const suffix = snapshot.platform === "macOS arm64" ? "mac-arm64-adhoc.dmg"
    : snapshot.platform === "Windows x64" ? "win-x64-unsigned.exe" : null;
  if (suffix && snapshot.downloadUrl === `${releases}/download/v${version}/OpenDirector-v${version}-${suffix}`) {
    return snapshot.downloadUrl;
  }
}

const listeners = new Set<(snapshot: UpdateSnapshot) => void>();
let latest: UpdateSnapshot | undefined;
let reading: Promise<UpdateSnapshot> | undefined;
let revision = 0;
let interval: number;

function publish(snapshot: UpdateSnapshot) {
  latest = snapshot;
  for (const listener of listeners) listener(snapshot);
  return snapshot;
}

function read() {
  const started = revision;
  return reading ??= request<UpdateSnapshot>("/updates", { signal: AbortSignal.timeout(12_000) })
    .then(value => started !== revision && latest ? latest : publish(value))
    .finally(() => { reading = undefined; });
}

function refresh() {
  if (!document.hidden) void read().catch(() => {});
}

async function change(action: string, body: object) {
  const value = await request<UpdateSnapshot>(`/updates/${action}`, {
    ...json("POST", body), signal: AbortSignal.timeout(15_000),
  });
  revision++;
  return publish(value);
}

export const updates: DesktopUpdates = globalThis.window?.opendirectorDesktop?.updates ?? {
  snapshot: read,
  check: () => change("check", {}),
  setAutomatic: (enabled: boolean) => change("automatic", { enabled }),
  skip: (version: string) => change("skip", { version }),
  subscribe(listener) {
    if (!listeners.size) {
      interval = window.setInterval(refresh, 30_000);
      document.addEventListener("visibilitychange", refresh);
    }
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
      if (!listeners.size) {
        window.clearInterval(interval);
        document.removeEventListener("visibilitychange", refresh);
      }
    };
  },
  async open(kind: string, version?: string) {
    const url = target(latest, kind, version);
    if (!url) return false;
    window.open(url, "_blank", "noopener,noreferrer");
    return true;
  },
};
