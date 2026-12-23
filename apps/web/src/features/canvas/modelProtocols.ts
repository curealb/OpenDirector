import type { ConnectionKind, ModelConfigInput } from "../../backend/models.ts";
import type { MessageKey } from "../../i18n/types";

export type ProtocolOption = readonly [
  ModelConfigInput["protocol"],
  MessageKey,
];

export const PROTOCOL_OPTIONS: Record<ConnectionKind, readonly ProtocolOption[]> = {
  agent: [["openai", "models.protocolOption.openaiAgent"]],
  image: [
    ["openai", "models.protocolOption.openaiImage"],
    ["openrouter", "models.protocolOption.openrouterImage"],
    ["volcengine", "models.protocolOption.volcengine"],
    ["bailian_image", "models.protocolOption.bailianImage"],
    ["vllm_omni_segmentation", "models.protocolOption.segmentation"],
    ["comfyui", "models.protocolOption.comfyuiImage"],
  ],
  video: [
    ["comfyui", "models.protocolOption.comfyuiLocal"],
    ["vllm_omni", "models.protocolOption.videos"],
    ["openrouter", "models.protocolOption.openrouterVideo"],
    ["minimax_video_v2", "models.protocolOption.minimaxVideo"],
    ["happywan_video", "models.protocolOption.happywanVideo"],
    ["runninghub", "models.protocolOption.runninghub"],
    ["kling_video", "models.protocolOption.klingVideo"],
    ["higgsfield_open", "models.protocolOption.higgsfieldOpen"],
    ["sandai_magi", "models.protocolOption.sandMagi"],
    ["opendev_magi", "models.protocolOption.opendevMagi"],
    ["bigmodel_video", "models.protocolOption.bigmodelVideo"],
    ["volcengine", "models.protocolOption.volcengine"],
    ["vllm_omni_segmentation", "models.protocolOption.segmentation"],
    ["vllm_omni_depth", "models.protocolOption.depth"],
    ["vllm_omni_bodies", "models.protocolOption.bodies"],
  ],
  audio: [
    ["openai", "models.protocolOption.tts"],
    ["volcengine", "models.protocolOption.volcengineAudio"],
    ["bailian_audio", "models.protocolOption.bailianAudio"],
    ["vllm_omni_music", "models.protocolOption.music"],
    ["vllm_omni_score", "models.protocolOption.score"],
    ["vllm_omni_asr", "models.protocolOption.asr"],
  ],
};

export function protocolLabel(
  kind: ConnectionKind,
  protocol: ModelConfigInput["protocol"],
): MessageKey {
  return PROTOCOL_OPTIONS[kind].find(([value]) => value === protocol)?.[1]
    ?? "models.protocolOption.openaiAgent";
}
