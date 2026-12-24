export const GIB = 1024 ** 3;

export interface LocalH3SpaceCatalogModel {
  commonArtifacts: string[];
  commonBytes?: number;
  artifactBytes?: Record<string, number>;
  capabilities: { id: string; artifacts: string[]; bytes?: number }[];
}

export function formatGiB(bytes: number, digits = 1) {
  return `${(bytes / GIB).toFixed(digits)} GiB`;
}

export function capabilityIncrements(
  model: LocalH3SpaceCatalogModel,
  selected: Iterable<string>,
  cachedArtifacts: Iterable<string> = [],
): Record<string, number> {
  const sizes = model.artifactBytes ?? {};
  const selectedSet = new Set(selected);
  const base = new Set([...model.commonArtifacts, ...cachedArtifacts]);
  const selectedArtifacts = new Set(base);
  for (const capability of model.capabilities) {
    if (!selectedSet.has(capability.id)) continue;
    for (const path of capability.artifacts) selectedArtifacts.add(path);
  }
  const result: Record<string, number> = {};
  const seen = new Set(base);
  for (const capability of model.capabilities) {
    if (!selectedSet.has(capability.id)) continue;
    let added = 0;
    for (const path of capability.artifacts) {
      if (seen.has(path)) continue;
      seen.add(path);
      added += sizes[path] ?? 0;
    }
    result[capability.id] = added;
  }
  for (const capability of model.capabilities) {
    if (selectedSet.has(capability.id)) continue;
    let added = 0;
    for (const path of capability.artifacts) {
      if (selectedArtifacts.has(path)) continue;
      added += sizes[path] ?? 0;
    }
    result[capability.id] = added;
  }
  return result;
}

export function spaceHasActivePlan(space: {
  capabilities: string[];
  installedCapabilities: string[];
}) {
  return space.capabilities.length > 0 || space.installedCapabilities.length > 0;
}
