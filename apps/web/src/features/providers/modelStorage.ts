import type { ModelStorageInput } from "../../backend/models.ts";

export interface LoadedModelStorage {
  bucket?: string | null;
  region?: string | null;
}

export function mergeLoadedStorage(
  current: ModelStorageInput,
  loaded: LoadedModelStorage,
): ModelStorageInput {
  return {
    accessKey: current.accessKey,
    secretKey: current.secretKey,
    bucket: current.bucket || loaded.bucket || "",
    region: current.region || loaded.region || "",
  };
}
