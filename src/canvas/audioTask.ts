import type { GenerationSettings } from "./model";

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

const known = new Set<string>(AUDIO_TASKS);
const languages = new Set<string>(DUBBING_LANGUAGES);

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
  subtitleAssetId?: string;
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
  if (task === "text2audio") return outputVideo;
  const target =
    settings.targetLanguage && languages.has(settings.targetLanguage)
      ? { targetLanguage: settings.targetLanguage as DubbingLanguage }
      : {};
  const source =
    settings.sourceLanguage && languages.has(settings.sourceLanguage)
      ? { sourceLanguage: settings.sourceLanguage as DubbingLanguage }
      : {};
  const subtitle =
    settings.subtitleAssetId && task === "dubbing"
      ? { subtitleAssetId: settings.subtitleAssetId }
      : {};
  return {
    taskType: task,
    ...outputVideo,
    ...(task === "dubbing" ? target : {}),
    ...(task === "dubbing" ? source : {}),
    ...subtitle,
  };
}

export function needsTargetLanguage(
  settings: Partial<GenerationSettings>,
  declared?: readonly string[],
): boolean {
  return chosenAudioTask(settings, declared) === "dubbing";
}

export function needsSubtitle(
  settings: Partial<GenerationSettings>,
  declared?: readonly string[],
): boolean {
  return chosenAudioTask(settings, declared) === "dubbing";
}

export interface SubtitleChoice {
  id: string;
  name: string;
}

export function subtitleChoices(
  assets: readonly {
    id: string;
    name?: string;
    kind?: string;
    mimeType?: string;
  }[],
): SubtitleChoice[] {
  return assets
    .filter(
      (asset) =>
        asset.kind === "text" &&
        (asset.mimeType ?? "").toLowerCase().startsWith(SUBTITLE_MIME),
    )
    .map((asset) => ({ id: asset.id, name: asset.name ?? asset.id }));
}
