/** Local MiniMax H3 runtime (managed ComfyUI + ModelScope weights). */
import { json, request } from "./api.ts";

export interface LocalH3InstallProgress {
  step?: string;
  artifact?: string;
  downloaded?: number;
  total?: number;
  percent?: number;
}

export interface LocalH3Capability {
  id: "t2v" | "i2v" | "flf2v" | "r2v";
  bytes: number;
  totalBytes: number;
  artifacts: string[];
}

export interface LocalH3Model {
  id: string;
  tier: string;
  kind: string;
  version: string;
  license: string;
  capabilities: LocalH3Capability[];
  totalBytes: number;
  commonArtifacts: string[];
  commonBytes: number;
  artifactBytes: Record<string, number>;
}

export interface LocalH3Catalog {
  models: LocalH3Model[];
}

export interface LocalH3Check {
  id: string;
  ok: boolean;
  detected: string;
  required: string;
}

export interface LocalH3SpaceVolume {
  volume: string;
  freeBytes: number;
  newDownloadBytes: number;
  longTermBytes: number;
  installPeakBytes: number;
  cachedBytes: number;
  deficitBytes: number;
}

export interface LocalH3SpaceRuntime {
  ready: boolean;
  state: "ready" | "partial" | "missing";
  cachedBytes: number;
  remainingDownloadBytes: number;
  reserveBytes: number;
  longTermBytes: number;
}

export interface LocalH3SpacePlan {
  capabilities: string[];
  installedCapabilities: string[];
  verifiedArtifacts: string[];
  runtime: LocalH3SpaceRuntime;
  volumes: LocalH3SpaceVolume[];
  totals: {
    newDownloadBytes: number;
    longTermBytes: number;
    installPeakBytes: number;
    cachedBytes: number;
    deficitBytes: number;
  };
  ok: boolean;
}

export interface LocalH3Hardware {
  gpuProbe: "available" | "unknown" | "empty";
  ok: boolean;
  detected: {
    gpu: string | null;
    vramMb: number | null;
    driver: string | null;
    ramBytes: number;
    diskFreeBytes: number;
  };
  required: {
    vramMb: number;
    recommendedVramMb: number;
    ramBytes: number;
    recommendedRamBytes: number;
    driverMajor: number;
    diskBytes: number;
  };
  checks: LocalH3Check[];
  space: LocalH3SpacePlan;
}

export interface LocalH3Artifact {
  path: string;
  bytes: number;
  installed: boolean;
}

export interface LocalH3Status {
  installed: boolean;
  root: string;
  platform_ok: boolean;
  source_version: string | null;
  env_ready: boolean;
  weights_ready: boolean;
  weights_bytes: number;
  missing: string[];
  capabilities: Record<string, boolean>;
  artifacts: LocalH3Artifact[];
  running: boolean;
  port: number | null;
  configuredPort: number;
  pid: number | null;
  tier: string;
  license: string;
  totalBytes: number;
  modelsBytes: number;
  install: {
    running: boolean;
    error: string | null;
    progress: LocalH3InstallProgress | null;
  };
}

export function localH3Catalog() {
  return request<LocalH3Catalog>("/local-h3/catalog");
}

export function localH3Hardware(capabilities: string[]) {
  return request<LocalH3Hardware>(
    `/local-h3/hardware?capabilities=${encodeURIComponent(capabilities.join(","))}`,
  );
}

export function localH3Status(capabilities: string[] = []) {
  const query = capabilities.length ? `?capabilities=${capabilities.join(",")}` : "";
  return request<LocalH3Status>(`/local-h3/status${query}`);
}

export function installLocalH3(acceptLicense: boolean, capabilities: string[]) {
  return request<{ started: boolean }>(
    "/local-h3/install",
    json("POST", { acceptLicense, capabilities }),
  );
}

export function uninstallLocalH3(params: {
  capabilities?: string[];
  models?: boolean;
  framework?: boolean;
}) {
  return request<LocalH3Status>("/local-h3/uninstall", json("POST", params));
}

export function setLocalH3Root(path: string, move = true) {
  return request<LocalH3Status>("/local-h3/root", json("PUT", { path, move }));
}

export function pickLocalH3Folder() {
  return request<{ path: string | null }>("/local-h3/pick-folder", json("POST", {}));
}
