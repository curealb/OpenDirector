import type {
  CharacterWorkshopData,
  WorkshopCharacter,
  WorkshopRun,
  WorkshopSegment,
} from "../../contracts/generated";

export function workshopRunIndex(runs: readonly WorkshopRun[] = []) {
  const byId = new Map<string, WorkshopRun>();
  const bySegment = new Map<string, WorkshopRun[]>();
  const latestVideo = new Map<string, WorkshopRun>();
  for (const run of runs) {
    byId.set(run.id, run);
    const group = bySegment.get(run.segmentId);
    if (group) group.push(run);
    else bySegment.set(run.segmentId, [run]);
    if (run.kind === "video" && !run.candidateHidden) latestVideo.set(run.segmentId, run);
  }
  return { byId, bySegment, latestVideo };
}

export type WorkshopRunIndex = ReturnType<typeof workshopRunIndex>;

export function workshopCandidates(data: CharacterWorkshopData, segmentId: string, videoOnly = false) {
  return data.runs
    .filter((run) => run.segmentId === segmentId && !run.keyframeOnly && run.kind !== "prompt")
    .map((run, index) => ({ run, number: run.candidateNumber ?? index + 1 }))
    .filter(({ run }) => !run.candidateHidden && (!videoOnly || run.kind === "video"))
    .sort((a, b) => a.number - b.number);
}

export function workshopGenerationDiscards(
  data: CharacterWorkshopData,
  segmentId: string,
  consumedId?: string,
  videoOnly = false,
  excluded?: ReadonlySet<string>,
) {
  const remaining = workshopCandidates(data, segmentId, videoOnly)
    .filter(({ run }) => run.id !== consumedId && !excluded?.has(run.id))
    .filter(({ run }) => run.result || !["failed", "cancelled"].includes(run.status) ||
      run.error === "workshop_binding_conflict");
  remaining.sort((a, b) => Number(!!a.run.result) - Number(!!b.run.result) || a.number - b.number);
  return remaining.slice(0, Math.max(0, remaining.length + 1 - 5)).filter(({ run }) => run.result);
}

export function sameWorkshopBindings(a: WorkshopSegment, b: WorkshopSegment) {
  const identity = (segment: WorkshopSegment) => segment.bindings.map(
    ({ id, label, characterId, anchors }) => [id, label, characterId, anchors],
  );
  return JSON.stringify(identity(a)) === JSON.stringify(identity(b));
}

function characterReferenceIdentity(
  characters: readonly WorkshopCharacter[],
  bindings: WorkshopSegment["bindings"],
) {
  const selected = new Set(bindings.map((binding) => binding.characterId));
  return JSON.stringify(
    characters
      .filter((character) => selected.has(character.id))
      .sort((a, b) => a.id.localeCompare(b.id))
      .map(({ id, images, mainImageId }) => ({
        id,
        mainImageId,
        images: images.map(({ assetId, revision, fingerprint, kind }) => ({
          assetId,
          revision,
          fingerprint,
          kind,
        })),
      })),
  );
}

export function matchingPrompt(
  data: Pick<CharacterWorkshopData, "source" | "characters" | "replacementScope" | "runs">,
  segment?: WorkshopSegment,
  runs = data.runs,
) {
  if (!segment || !data.source) return;
  const references = characterReferenceIdentity(data.characters, segment.bindings);
  for (let i = runs.length - 1; i >= 0; i--) {
    const r = runs[i]!;
    if (r.segmentId === segment.id && r.kind !== "frame" &&
        (r.kind !== "prompt" || r.status === "succeeded") &&
        (r.replacementScope ?? "whole") === (data.replacementScope ?? "whole") &&
        r.prompt && r.rules === (segment.rules ?? "") &&
        r.source.assetId === data.source.assetId &&
        r.source.revision === data.source.revision &&
        r.source.fingerprint === data.source.fingerprint &&
        r.segment.start === segment.start && r.segment.end === segment.end &&
        sameWorkshopBindings(r.segment, segment) &&
        characterReferenceIdentity(r.characters, segment.bindings) === references) return r;
  }
}

export function workshopResultClips(segment: WorkshopSegment) {
  if (segment.intent === "keep")
    return [{ start: segment.start, end: segment.end, runId: null }];
  if (segment.adoptedRunId)
    return [
      { start: segment.start, end: segment.end, runId: segment.adoptedRunId },
    ];
  return segment.resultClips ?? [];
}
export function workshopResultReady(segment: WorkshopSegment, clips = workshopResultClips(segment)) {
  let end = segment.start;
  for (const clip of clips) {
    if (Math.abs(clip.start - end) > 1e-6) return false;
    end = clip.end;
  }
  return Math.abs(end - segment.end) < 1e-6;
}
export function isWorkshopVideoPreview(
  run: WorkshopRun,
  segment: WorkshopSegment,
  source: CharacterWorkshopData["source"],
  characters: CharacterWorkshopData["characters"],
) {
  return (
    !!source &&
    run.segmentId === segment.id &&
    run.kind === "video" &&
    run.status === "succeeded" &&
    run.result?.kind === "video" &&
    run.source.assetId === source.assetId &&
    run.source.revision === source.revision &&
    run.source.fingerprint === source.fingerprint &&
    run.segment.start === segment.start &&
    run.segment.end === segment.end &&
    characterReferenceIdentity(run.characters, segment.bindings) ===
      characterReferenceIdentity(characters, segment.bindings)
  );
}

export function isWorkshopVideoCandidate(
  run: WorkshopRun,
  segment: WorkshopSegment,
  source: CharacterWorkshopData["source"],
  characters: CharacterWorkshopData["characters"],
) {
  return isWorkshopVideoPreview(run, segment, source, characters) &&
    sameWorkshopBindings(run.segment, segment);
}

export function workshopCurrentCandidate(
  data: CharacterWorkshopData,
  segment: WorkshopSegment,
  runs = data.runs,
) {
  if (segment.intent === "keep" || segment.adoptedRunId || segment.resultClips != null)
    return undefined;
  for (let i = runs.length - 1; i >= 0; i--) {
    const run = runs[i]!;
    if ((segment.selectedRunId ? run.id === segment.selectedRunId : !run.candidateHidden) &&
        isWorkshopVideoCandidate(run, segment, data.source, data.characters)) return run;
  }
}

export function workshopLastFrame(segment: WorkshopSegment, fps: number) {
  return Math.max(segment.start, (Math.ceil(segment.end * fps - 1e-6) - 1) / fps);
}

function uuidBytes(value: string) {
  const hex = value.replaceAll("-", "");
  if (!/^[0-9a-f]{32}$/i.test(hex)) throw new TypeError("Invalid UUID");
  return Uint8Array.from({ length: 16 }, (_, index) =>
    Number.parseInt(hex.slice(index * 2, index * 2 + 2), 16));
}

async function uuid5(namespace: string, name: string) {
  const prefix = uuidBytes(namespace);
  const suffix = new TextEncoder().encode(name);
  const input = new Uint8Array(prefix.length + suffix.length);
  input.set(prefix);
  input.set(suffix, prefix.length);
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-1", input));
  digest[6] = (digest[6]! & 0x0f) | 0x50;
  digest[8] = (digest[8]! & 0x3f) | 0x80;
  const value = [...digest.slice(0, 16)]
    .map((byte) => byte.toString(16).padStart(2, "0")).join("");
  return `${value.slice(0, 8)}-${value.slice(8, 12)}-${value.slice(12, 16)}-${value.slice(16, 20)}-${value.slice(20)}`;
}

export async function workshopTimelineDocumentId(
  mode: "export" | "download",
  identity: string,
) {
  return uuid5(mode === "download" ? await uuid5(identity, "workshop-render-timeline") : identity,
    "timeline-document");
}

export function workshopResultAt(
  data: CharacterWorkshopData,
  segment: WorkshopSegment,
  time: number,
  index: WorkshopRunIndex,
) {
  const local = Math.max(segment.start, Math.min(segment.end - 1e-7, time));
  const clip = workshopResultClips(segment).find(
    (c) => local >= c.start && local < c.end,
  );
  if (!clip) return undefined;
  const run = clip.runId ? index.byId.get(clip.runId) : undefined;
  const asset = clip.runId ? run?.result : data.source;
  return asset
    ? {
        asset,
        offset: run?.segment.start ?? 0,
        start: clip.start,
        end: clip.end,
        key: `${asset.assetId}:${clip.start}:${clip.end}`,
      }
    : undefined;
}
