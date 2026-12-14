import type { Asset } from "../../contracts/generated.ts";

export interface VideoCompatibilityIssue {
  reason: "unsupportedAudio" | "mkvUnverifiedAudio" | "playbackError";
  audioCodecs: string[];
}

const UNSUPPORTED_BROWSER_AUDIO_CODECS = new Set([
  "ac3",
  "eac3",
  "dts",
  "dca",
  "truehd",
  "mlp",
  "pcm_bluray",
  "pcm_dvd",
]);

const AUDIO_CODEC_LABELS: Record<string, string> = {
  ac3: "AC-3",
  eac3: "E-AC-3",
  dts: "DTS",
  dca: "DTS",
  truehd: "TrueHD",
  mlp: "MLP",
  pcm_bluray: "PCM",
  pcm_dvd: "PCM",
};

export function formatAudioCodecLabel(codec: string): string {
  const normalized = codec.trim().toLowerCase();
  return AUDIO_CODEC_LABELS[normalized] ?? normalized.toUpperCase();
}

export function isMkvAsset(asset: Asset | undefined): boolean {
  if (!asset || asset.kind !== "video") return false;
  return (
    asset.metadata.mimeType === "video/x-matroska" ||
    /\.mkv$/i.test(asset.name)
  );
}

/**
 * Determine whether a video asset is likely to play silently or fail decoding
 * in standard browser `<video>` playback. Returns `null` when compatible.
 */
export function inspectVideoPlaybackCompatibility(
  asset: Asset | undefined,
  options: { playbackError?: boolean } = {},
): VideoCompatibilityIssue | null {
  if (!asset || asset.kind !== "video") return null;

  const rawCodecs = asset.metadata.audioCodecs;
  if (Array.isArray(rawCodecs) && rawCodecs.length > 0) {
    const normalized = rawCodecs
      .map((codec) => codec.trim().toLowerCase())
      .filter(Boolean);
    const unsupported = Array.from(
      new Set(normalized.filter((codec) => UNSUPPORTED_BROWSER_AUDIO_CODECS.has(codec))),
    );
    const hasCompatibleTrack = normalized.some(
      (codec) => !UNSUPPORTED_BROWSER_AUDIO_CODECS.has(codec),
    );
    // Flag when all audio tracks (or the primary default track) are unsupported.
    if (
      unsupported.length > 0 &&
      (!hasCompatibleTrack || UNSUPPORTED_BROWSER_AUDIO_CODECS.has(normalized[0]))
    ) {
      return {
        reason: "unsupportedAudio",
        audioCodecs: unsupported.map(formatAudioCodecLabel),
      };
    }
  } else if (
    isMkvAsset(asset) &&
    rawCodecs == null &&
    asset.metadata.hasAudio !== false
  ) {
    return { reason: "mkvUnverifiedAudio", audioCodecs: [] };
  }

  if (options.playbackError) {
    return { reason: "playbackError", audioCodecs: [] };
  }
  return null;
}
