import type { MessageKey } from "../../i18n/types.ts";

export interface ArtifactVersion {
  role?: string | null;
  variant?: string | null;
  track?: string | null;
}

export interface ArtifactNoteVersion extends ArtifactVersion {
  targetLanguage?: string | null;
}

const SOURCE_DETAILS = new Set(["source_srt", "source_jsonl"]);

const ROLES: Record<string, MessageKey> = {
  last_frame: "canvasNodes.version.artifact.last_frame",
  audio_track: "canvasNodes.version.artifact.audio_track",
  subtitle: "canvasNodes.version.artifact.subtitle",
  dubbed_video: "canvasNodes.version.artifact.dubbed_video",
};

export function artifactRoleKey(version: ArtifactVersion): MessageKey | null {
  return version.role && version.role !== "primary"
    ? (ROLES[version.role] ?? null)
    : null;
}

const DETAILS: Record<string, MessageKey> = {
  "speaker": "canvasNodes.version.artifact.speaker",
  "sfx": "canvasNodes.version.artifact.sfx",
  "bgm": "canvasNodes.version.artifact.bgm",
  "composite": "canvasNodes.version.artifact.composite",
  "target_srt": "canvasNodes.version.artifact.target_subtitle",
  "target_jsonl": "canvasNodes.version.artifact.target_jsonl",
  "source_srt": "canvasNodes.version.artifact.source_subtitle",
  "source_jsonl": "canvasNodes.version.artifact.source_jsonl",
};

export function artifactDetail(version: ArtifactVersion): string {
  return version.track ?? version.variant ?? "";
}

function artifactLanguageKey(version: ArtifactNoteVersion): MessageKey | null {
  const detail = version.track?.split(":", 1)[0] ?? version.variant;
  if (detail && SOURCE_DETAILS.has(detail)) return null;
  return version.targetLanguage
    ? (`generation.language.${version.targetLanguage}` as MessageKey)
    : null;
}

export function artifactNote(
  version: ArtifactNoteVersion,
  translate: (key: MessageKey) => string,
): string {
  const detailKey = artifactDetailKey(version);
  const languageKey = artifactLanguageKey(version);
  return [
    detailKey ? translate(detailKey) : artifactDetail(version),
    languageKey ? translate(languageKey) : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

export function artifactDetailKey(version: ArtifactVersion): MessageKey | null {
  if (version.track) {
    return DETAILS[version.track.split(":", 1)[0]] ?? null;
  }
  return version.variant ? (DETAILS[version.variant] ?? null) : null;
}

export function adoptableVersion(version: ArtifactVersion): boolean {
  return !version.role || version.role === "primary";
}

export interface ArtifactJobVersion extends ArtifactVersion {
  inputSnapshot?: {
    spec?: { kind?: string; parameters?: object };
  } | null;
}

export function isSeparationTrack(version: ArtifactJobVersion): boolean {
  const spec = version.inputSnapshot?.spec;
  const parameters = spec?.parameters as { taskType?: string } | undefined;
  return Boolean(
    spec?.kind === "audio" && parameters?.taskType === "separation",
  );
}
