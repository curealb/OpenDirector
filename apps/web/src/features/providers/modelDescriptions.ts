import { getActiveLocale, tNow } from "../../i18n/messages.ts";

const MINIMAX_DESCRIPTIONS: Record<string, string> = {
  "MiniMax-H3": "高品质视频创作",
  "MiniMax-H3-Highspeed": "兼顾生成质量与速度",
  "MiniMax-H3-Lite": "轻量版本",
  "MiniMax-H3-Max": "极速生成",
};

const EN_MINIMAX_DESCRIPTIONS: Record<string, string> = {
  "MiniMax-H3": "Premium video creation",
  "MiniMax-H3-Highspeed": "Balanced quality and speed",
  "MiniMax-H3-Lite": "Lightweight version",
  "MiniMax-H3-Max": "Fast generation",
};

export function modelDescription(model: { protocol?: string | null; modelId: string }) {
  if (model.protocol === "happywan_video") {
    if (model.modelId === "happywan") return tNow("models.service.happywanDescription");
    if (model.modelId === "happywan-prime") return tNow("models.service.happywanPrimeDescription");
    return undefined;
  }
  if ((model.protocol === "kling_video" && model.modelId === "kling-4.5-preview") ||
      (model.protocol === "runninghub" && model.modelId === "kling-v4.5-preview") ||
      (model.protocol === "higgsfield_open" && model.modelId === "kling-video/v4.5-preview"))
    return getActiveLocale() === "en-US"
      ? "Kling 4.5 Preview · Text or frames, 480p drafts and 1080p finals"
      : "可灵 4.5 预览版 · 文生、首尾帧，480p 样片与 1080p 正片";
  if (model.protocol === "kling_video" && model.modelId === "kling-4.0-flash")
    return getActiveLocale() === "en-US"
      ? "720P text, first-frame and image-reference video, 3–20 seconds, native audio"
      : "720P 文生、首帧与图片参考，3–20 秒，包含原生音频";
  if (model.protocol === "kling_video" && model.modelId === "kling-4.0")
    return getActiveLocale() === "en-US"
      ? "Text, first/last frames and image references with native audio"
      : "文生、首尾帧与图片参考，包含原生音频";
  if (model.protocol !== "minimax_video_v2") return undefined;
  const source =
    getActiveLocale() === "en-US"
      ? EN_MINIMAX_DESCRIPTIONS
      : MINIMAX_DESCRIPTIONS;
  return source[model.modelId];
}
