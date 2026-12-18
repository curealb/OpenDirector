import type { ModelConfigInput } from "../../backend/models.ts";
import type { ModelConfig, ModelKind } from "../../backend/rules.ts";
import { getActiveLocale } from "../../i18n/messages.ts";

/** Preset labels are product copy; ids, protocols and URLs stay stable. */
const EN_NAMES: Record<string, string> = {
  "智谱 BigModel 视频": "Zhipu BigModel video",
  "OpenAI 兼容": "OpenAI compatible",
  "MiniMax（中国站）": "MiniMax (China)",
  "MiniMax（国际站）": "MiniMax (Global)",
  "MiniMax 官方视频": "MiniMax official video",
  "智谱 BigModel": "Zhipu BigModel",
  "阿里云百炼": "Alibaba Cloud Model Studio",
  "阿里云百炼（北京）": "Alibaba Cloud Model Studio (Beijing)",
  "月之暗面 Kimi 开放平台": "Moonshot Kimi Open Platform",
  "月之暗面 Kimi Code 订阅": "Moonshot Kimi Code subscription",
  "可灵官方视频": "Kling official video",
  "MiniMax 官方图片": "MiniMax Official Images",
  "MiniMax 官方语音": "MiniMax Official Speech",
  "MOSS 开放平台": "MOSS Open Platform",
  "火山方舟 / Agent Plan": "Volcano Ark / Agent Plan",
  "OpenDev 视频": "OpenDev video",
  "火山方舟 / 内容生成": "Volcano Ark / Content Generation",
  "vLLM-Omni 图片接口": "vLLM-Omni image API",
  "vLLM-Omni 语音合成接口": "vLLM-Omni speech synthesis API",
  "vLLM-Omni 音乐生成接口": "vLLM-Omni music generation API",
  "vLLM-Omni 扒谱接口": "vLLM-Omni transcription API",
  "vLLM-Omni 视频接口": "vLLM-Omni video API",
  "vLLM-Omni 分割接口": "vLLM-Omni segmentation API",
  "vLLM-Omni 深度接口": "vLLM-Omni depth API",
  "vLLM-Omni 三维人体接口": "vLLM-Omni 3D body API",
};

const EN_OPTION_LABELS: Record<string, string> = {
  图片接口: "Image API",
  语音合成接口: "Speech synthesis API",
  音乐生成接口: "Music generation API",
  扒谱接口: "Transcription API",
  视频接口: "Video API",
  分割接口: "Segmentation API",
  深度接口: "Depth API",
  三维人体接口: "3D body API",
};

const EN_GROUPS: Record<string, string> = {
  "OpenDev 视频": "OpenDev video",
  "vLLM-Omni 兼容": "vLLM-Omni compatible",
  "自定义 API": "Custom API",
};

function providerName(value: string): string {
  return getActiveLocale() === "en-US" ? (EN_NAMES[value] ?? value) : value;
}

function optionLabel(value: string): string {
  return getActiveLocale() === "en-US"
    ? (EN_OPTION_LABELS[value] ?? value)
    : value;
}

function groupLabel(value: string | undefined): string | undefined {
  if (!value) return value;
  return getActiveLocale() === "en-US" ? (EN_GROUPS[value] ?? value) : value;
}

export interface ProviderPreset {
  id: string;
  name: string;
  logoOrganization: string;
  group?: string;
  optionLabel?: string;
  kinds: ModelKind[];
  url: string;
  workspaceUrlPattern?: RegExp;
  protocol: ModelConfigInput["protocol"];
  connectionType: ModelConfigInput["connectionType"];
  authMode: ModelConfigInput["authMode"];
  modelsByKind?: Partial<Record<ModelKind, readonly string[]>>;
}

export const PROVIDER_PRESETS: ProviderPreset[] = [
  {
    id: "higgsfield-open",
    logoOrganization: "Higgsfield",
    name: "Higgsfield Open",
    kinds: ["video"],
    url: "https://api.higgsfield.ai",
    protocol: "higgsfield_open",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { video: ["sand/magi-2", "kling-video/v4.5-preview"] },
  },
  {
    id: "bigmodel-video",
    name: "智谱 BigModel 视频",
    logoOrganization: "zai-org",
    kinds: ["video"],
    url: "https://open.bigmodel.cn/api/paas/v4",
    protocol: "bigmodel_video",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { video: ["cogvideox-3"] },
  },
  {
    id: "custom",
    name: "OpenAI 兼容",
    logoOrganization: "openai",
    kinds: ["agent", "image", "audio"],
    url: "https://api.openai.com/v1",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
  },
  {
    id: "bigmodel",
    name: "智谱 BigModel",
    logoOrganization: "zai-org",
    kinds: ["image"],
    url: "https://open.bigmodel.cn/api/paas/v4",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { image: ["glm-image"] },
  },

  {
    id: "minimax-agent",
    logoOrganization: "MiniMaxAI",
    name: "MiniMax（中国站）",
    kinds: ["agent"],
    url: "https://api.minimax.cn/v1",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { agent: ["MiniMax-M4", "MiniMax-M3.1-Flash"] },
  },
  {
    id: "minimax-agent-global",
    logoOrganization: "MiniMaxAI",
    name: "MiniMax（国际站）",
    kinds: ["agent"],
    url: "https://api.minimax.io/v1",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { agent: ["MiniMax-M4", "MiniMax-M3.1-Flash"] },
  },
  {
    id: "minimax-image",
    logoOrganization: "MiniMaxAI",
    name: "MiniMax 官方图片",
    kinds: ["image"],
    url: "https://api.minimax.cn/v1",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { image: ["MiniMax-H3-Image", "MiniMax-H3-Image-Highspeed"] },
  },
  {
    id: "minimax-speech",
    logoOrganization: "MiniMaxAI",
    name: "MiniMax 官方语音",
    kinds: ["audio"],
    url: "https://api.minimax.cn/v1",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { audio: ["speech-2.8-hd", "speech-2.8-turbo"] },
  },
  {
    id: "minimax-video",
    logoOrganization: "MiniMaxAI",
    name: "MiniMax 官方视频",
    kinds: ["video"],
    url: "https://api.minimax.cn/v2",
    protocol: "minimax_video_v2",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: {
      video: ["MiniMax-H3", "MiniMax-H3-Highspeed", "MiniMax-H3-Lite", "MiniMax-H3-Max"],
    },
  },
  {
    id: "bailian-video",
    name: "阿里云百炼",
    logoOrganization: "Wan-AI",
    kinds: ["video"],
    url: "",
    protocol: "happywan_video",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { video: ["happywan", "happywan-prime"] },
  },
  {
    id: "runninghub",
    logoOrganization: "RunningHub",
    name: "RunningHub",
    kinds: ["video"],
    url: "https://www.runninghub.cn/openapi/v2",
    protocol: "runninghub",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { video: ["kling-v4.5-preview"] },
  },
  {
    id: "kling-video",
    logoOrganization: "KlingAI",
    name: "可灵官方视频",
    kinds: ["video"],
    url: "https://api-beijing.klingai.com",
    protocol: "kling_video",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { video: ["kling-4.0", "kling-4.0-flash", "kling-4.5-preview"] },
  },
  {
    id: "deepseek",
    logoOrganization: "deepseek-ai",
    name: "DeepSeek",
    kinds: ["agent"],
    url: "https://api.deepseek.com/v1",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
  },
  {
    id: "bailian-beijing",
    logoOrganization: "Qwen",
    name: "阿里云百炼（北京）",
    kinds: ["agent"],
    url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    workspaceUrlPattern: /^https:\/\/[a-z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com\/compatible-mode\/v1$/,
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { agent: ["qwen3.8-max"] },
  },
  {
    // Token billing on the open platform; keys come from platform.kimi.com.
    id: "kimi",
    logoOrganization: "moonshotai",
    name: "月之暗面 Kimi 开放平台",
    kinds: ["agent"],
    url: "https://api.moonshot.cn/v1",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
  },
  {
    // Subscription quota on Kimi Code; a separate key from the open platform one.
    id: "kimi-coding",
    logoOrganization: "moonshotai",
    name: "月之暗面 Kimi Code 订阅",
    kinds: ["agent"],
    url: "https://api.kimi.com/coding/v1",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
  },
  {
    id: "atlascloud",
    logoOrganization: "AtlasCloud",
    name: "Atlas Cloud",
    kinds: ["agent"],
    url: "https://api.atlascloud.ai/v1",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
  },
  {
    id: "zhipu",
    logoOrganization: "zai-org",
    name: "智谱 BigModel",
    kinds: ["agent", "audio"],
    url: "https://open.bigmodel.cn/api/paas/v4",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: {
      agent: ["glm-5.3", "glm-5.3-flash", "glm-5.2"],
      audio: ["glm-tts"],
    },
  },
  {
    id: "moss",
    logoOrganization: "OpenMOSS-Team",
    name: "MOSS 开放平台",
    kinds: ["image", "audio"],
    url: "https://api.mosi.cn/v1",
    protocol: "openai",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: {
      image: ["moss-image-sft-1.0", "moss-image-base-1.0"],
      audio: [
        "moss-tts-1.5-flash",
        "moss-tts-1.0-pro",
        "moss-tts-1.5-flash-2026-06-26",
        "moss-tts-1.0-pro-2026-02-07",
      ],
    },
  },

  {
    id: "ark",
    logoOrganization: "ByteDance-Seed",
    name: "火山方舟 / Agent Plan",
    kinds: ["image", "video", "audio"],
    url: "https://ark.cn-beijing.volces.com/api/plan/v3",
    protocol: "volcengine",
    connectionType: "api",
    authMode: "bearer",
    // Agent Plan documents these per modality; picking the provider selects
    // them so the composer has a working model without a discovery round.
    // https://ark.volcengine.com/region:cn-beijing/docs/agent-plan-personal-visual-models
    // https://ark.volcengine.com/region:cn-beijing/docs/agent-plan-personal-voice-model
    modelsByKind: {
      image: [
        "doubao-seedream-5.5",
        "doubao-seedream-5.0-pro",
        "doubao-seedream-5.0-flash",
      ],
      video: [
        "doubao-seedance-2.5",
        "doubao-seedance-2.5-flash",
        "doubao-seedance-2.0",
        "doubao-seedance-2.0-fast",
        "doubao-seedance-2.0-mini",
      ],
      // The voice API keys the model by X-Api-Resource-Id, not a model path.
      audio: ["seed-tts-2.0"],
    },
  },
  {
    id: "opendev-magi-2",
    logoOrganization: "OpenDev",
    name: "OpenDev 视频",
    group: "OpenDev 视频",
    optionLabel: "MAGI-2",
    kinds: ["video"],
    url: "https://api.openai-next.com",
    protocol: "opendev_magi",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { video: ["magi-2"] },
  },
  {
    id: "opendev-seedance",
    logoOrganization: "OpenDev",
    name: "OpenDev 视频",
    group: "OpenDev 视频",
    optionLabel: "Seedance",
    kinds: ["video"],
    url: "https://api.openai-next.com/seedance/api/v3",
    protocol: "volcengine",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { video: ["doubao-seedance-2-0-260128"] },
  },
  {
    id: "ark-content",
    logoOrganization: "ByteDance-Seed",
    name: "火山方舟 / 内容生成",
    kinds: ["audio"],
    url: "https://ark.cn-beijing.volces.com/api/v3",
    protocol: "volcengine",
    connectionType: "api",
    authMode: "bearer",
    modelsByKind: { audio: ["doubao-seed-audio-1-5-261128"] },
  },
  ...(
    [
      ["vllm-omni-image", "vLLM-Omni 图片接口", "openai", ["image"]],
      ["vllm-omni-speech", "vLLM-Omni 语音合成接口", "openai", ["audio"]],
      [
        "vllm-omni-music",
        "vLLM-Omni 音乐生成接口",
        "vllm_omni_music",
        ["audio"],
      ],
      ["vllm-omni-score", "vLLM-Omni 扒谱接口", "vllm_omni_score", ["audio"]],
      ["vllm-omni-video", "vLLM-Omni 视频接口", "vllm_omni", ["video"]],
      [
        "vllm-omni-segmentation",
        "vLLM-Omni 分割接口",
        "vllm_omni_segmentation",
        ["image", "video", "vision"],
      ],
      ["vllm-omni-depth", "vLLM-Omni 深度接口", "vllm_omni_depth", ["video"]],
      ["vllm-omni-bodies", "vLLM-Omni 三维人体接口", "vllm_omni_bodies", ["video"]],
    ] as const
  ).map(([id, name, protocol, kinds]) => ({
    id,
    name,
    group: "vLLM-Omni",
    logoOrganization: "vllm-project",
    optionLabel: name.replace("vLLM-Omni ", ""),
    protocol,
    kinds: [...kinds],
    url: "",
    connectionType: "self_hosted" as const,
    authMode: "none" as const,
  })),
];

export function needsObjectStorage(
  protocol: ModelConfig["protocol"],
  modelIds: readonly string[],
  kind?: ModelConfig["kind"],
): boolean {
  return (
    protocol === "volcengine" &&
    (modelIds.includes("doubao-seed-audio-1-5-261128") ||
      (kind === "video" && modelIds.length > 0))
  );
}

export function providerPresetFor(model: ModelConfig): string {
  const url = model.url.replace(/\/+$/, "");
  const candidates = PROVIDER_PRESETS.filter(
    (preset) =>
      preset.connectionType === "api" &&
      preset.protocol !== "openai" &&
      preset.protocol === model.protocol &&
      preset.kinds.includes(model.kind),
  );
  const explicit =
    candidates.find((preset) => preset.url.replace(/\/+$/, "") === url) ??
    candidates[0];
  if (explicit) return explicit.id;
  const deployed = PROVIDER_PRESETS.find(
    (preset) =>
      preset.connectionType === "self_hosted" &&
      preset.protocol === model.protocol &&
      preset.kinds.includes(model.kind),
  );
  if (deployed && model.connectionType === "self_hosted") return deployed.id;
  if (model.connectionType === "self_hosted") return "custom";
  return (
    PROVIDER_PRESETS.find(
      (preset) =>
        preset.kinds.includes(model.kind) &&
        preset.protocol === model.protocol &&
        (preset.url === url || preset.workspaceUrlPattern?.test(url)),
    )?.id ?? "custom"
  );
}

export function providerOptions(
  kind: ModelKind,
  allowProtocol?: (protocol: ModelConfig["protocol"]) => boolean,
): Pick<
  ProviderPreset,
  "id" | "name" | "logoOrganization" | "group" | "optionLabel"
>[] {
  return PROVIDER_PRESETS.filter((preset) => preset.kinds.includes(kind) &&
    (!allowProtocol || allowProtocol(preset.protocol))).map(
    (preset) => ({
      ...preset,
      name: providerName(preset.name),
      optionLabel: preset.optionLabel
        ? optionLabel(preset.optionLabel)
        : preset.optionLabel,
      group: groupLabel(
        preset.group === "vLLM-Omni" ? "vLLM-Omni 兼容" : (preset.group ?? "自定义 API"),
      ),
    }),
  );
}

export function providerLabel(model: ModelConfig) {
  if (model.protocol === "comfyui") {
    return getActiveLocale() === "en-US" ? "Local model" : "本地模型";
  }
  return (
    providerOptions(model.kind).find(
      (item) => item.id === providerPresetFor(model),
    )?.name ??
    (getActiveLocale() === "en-US" ? "Custom service" : "未预设服务")
  );
}

export function reusableServices(
  models: readonly ModelConfig[],
  allowedSources: readonly { kind: string; protocol: string }[],
): ModelConfig[] {
  const seen = new Set<string>();
  return models.filter((model) => {
    if (!allowedSources.some(({ kind, protocol }) =>
      model.kind === kind && model.protocol === protocol)) return false;
    const key = JSON.stringify([model.providerId ?? model.id, model.kind, model.protocol, model.url]);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function matchingConnections(
  models: ModelConfig[],
  kind: ModelKind,
  value: ModelConfigInput,
): ModelConfig[] {
  const address = value.url.replace(/\/+$/, "");
  return reusableServices(models, [{ kind, protocol: value.protocol }])
    .filter((model) => model.url.replace(/\/+$/, "") === address);
}
