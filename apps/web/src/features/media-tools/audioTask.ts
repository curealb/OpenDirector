import type { GenerationSettings } from "../providers/model";
import type { VoiceSelection } from "../../contracts/generated.ts";

export const AUDIO_TASKS = [
  "text2audio",
  "dubbing",
  "separation",
] as const;
export type AudioTask = (typeof AUDIO_TASKS)[number];

export const DUBBING_LANGUAGES = [
  "zh",
  "en",
  "ja",
  "ko",
  "es",
  "fr",
  "de",
  "it",
  "pt",
  "ru",
  "ar",
  "th",
  "vi",
  "id",
  "ms",
  "tr",
  "hi",
] as const;
export type DubbingLanguage = (typeof DUBBING_LANGUAGES)[number];

export const SUBTITLE_MIME = "application/x-subrip";

export const SEED_AUDIO_VOICE_PRESETS = [
  "zh_female_vv_uranus_bigtts",
  "zh_female_xiaohe_uranus_bigtts",
  "zh_male_m191_uranus_bigtts",
  "zh_male_liufei_uranus_bigtts",
  "zh_female_shuangkuaisisi_uranus_bigtts",
  "zh_female_tianmeitaozi_uranus_bigtts",
] as const;

export function presetVoiceSelection(
  voiceId: string,
  connectionId: string | undefined,
  name: string,
): VoiceSelection | undefined {
  if (
    !connectionId ||
    !(SEED_AUDIO_VOICE_PRESETS as readonly string[]).includes(voiceId)
  )
    return undefined;
  return {
    connectionId,
    voiceId,
    name,
    source: "builtin",
    hasReferenceAudio: false,
    embeddingDim: null,
    refText: null,
  };
}

const known = new Set<string>(AUDIO_TASKS);
const languages = new Set<string>(DUBBING_LANGUAGES);

export function validDubbingLanguage(
  value: string | undefined,
): DubbingLanguage | undefined {
  return value && languages.has(value) ? (value as DubbingLanguage) : undefined;
}

export function defaultDubbingTargetLanguage(
  sourceLanguage?: string,
): DubbingLanguage {
  return sourceLanguage === "en" ? "zh" : "en";
}

export function retitleDubbingLanguage(
  title: string,
  previous: string,
  next: string,
): string {
  if (!title || !previous || !next || previous === next) return title;
  const body = title.trimEnd();
  if (body.endsWith(previous)) {
    return `${body.slice(0, -previous.length)}${next}${title.slice(body.length)}`;
  }
  const token = `· ${previous}`;
  return title.includes(token) ? title.replace(token, `· ${next}`) : title;
}

export function quotedSpeech(prompt: string | undefined): string | null {
  if (!prompt) return null;
  const lines = [...prompt.matchAll(/[“"]([^“”"\n]+)[”"]/g)]
    .map((match) => match[1].trim())
    .filter(Boolean);
  return lines.length ? lines.join("\n") : null;
}

export function validPublicVideoUrl(value: string | undefined): string | undefined {
  const url = value?.trim();
  if (!url || url.length > 2048 || /\s/.test(url)) return undefined;
  try {
    const parsed = new URL(url);
    if (
      (parsed.protocol !== "http:" && parsed.protocol !== "https:") ||
      !parsed.hostname ||
      parsed.username ||
      parsed.password
    )
      return undefined;
    return url;
  } catch {
    return undefined;
  }
}

export function declaredAudioTasks(declared?: readonly string[]): AudioTask[] {
  return (declared ?? []).filter((task): task is AudioTask => known.has(task));
}

export function chosenAudioTask(
  settings: Partial<GenerationSettings>,
  declared?: readonly string[],
): AudioTask {
  if (declared === undefined)
    return settings.audioTask === "dubbing" ||
      settings.audioTask === "separation"
      ? settings.audioTask
      : "text2audio";
  const available = declaredAudioTasks(declared);
  if (!available.length) return "text2audio";
  const chosen = settings.audioTask;
  if (
    chosen === "text2audio" ||
    chosen === "dubbing" ||
    chosen === "separation"
  )
    return available.includes(chosen) ? chosen : available[0];
  return available[0];
}

export interface AudioTaskParameters {
  taskType?: AudioTask;
  outputVideo?: boolean;
  targetLanguage?: DubbingLanguage;
  sourceLanguage?: DubbingLanguage;
  generateSubtitles?: boolean;
  videoUrl?: string;
}

export function audioTaskParameters(
  settings: Partial<GenerationSettings>,
  declared?: readonly string[],
): AudioTaskParameters {
  const task = chosenAudioTask(settings, declared);
  const outputVideo =
    settings.outputVideo === true && task === "text2audio"
      ? { outputVideo: true }
      : {};
  const videoUrl =
    task === "separation" ? undefined : validPublicVideoUrl(settings.videoUrl);
  const linkedVideo = videoUrl ? { videoUrl } : {};
  if (task === "text2audio") return { ...outputVideo, ...linkedVideo };
  const sourceLanguage = validDubbingLanguage(settings.sourceLanguage);
  const dubbingFields =
    task === "dubbing"
      ? {
          targetLanguage:
            validDubbingLanguage(settings.targetLanguage) ??
            defaultDubbingTargetLanguage(sourceLanguage),
          ...(sourceLanguage ? { sourceLanguage } : {}),
        }
      : {};
  const generatedSubtitles =
    task === "dubbing" && settings.generateSubtitles === false
      ? { generateSubtitles: false }
      : {};
  return {
    taskType: task,
    ...outputVideo,
    ...linkedVideo,
    ...dubbingFields,
    ...generatedSubtitles,
  };
}
