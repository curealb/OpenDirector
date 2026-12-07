/** Localize persisted generation failures from their stable category and text. */
import type { GenerationFailure } from "../contracts/generated.ts";
import type { Translate } from "../i18n/I18nProvider.tsx";
import type { MessageKey } from "../i18n/types.ts";
import { defaultTranslate } from "./assistantTranslate.ts";
import { capabilityErrorText } from "./capabilityErrorText.ts";

/**
 * The backend stores Chinese diagnostics in the job record. Known messages map
 * to a specific translation; category and status cover new or provider-defined
 * messages without ever showing Chinese in the English interface.
 */
const BY_MESSAGE: Record<string, MessageKey> = {
  "原请求的 Higgsfield API Key ID 已变化，请恢复原连接后再恢复任务。": "errors.generationFailure.higgsfieldAccount",
  "供应商判定提示词或参考图片违反内容政策，已拒绝生成。": "errors.generationFailure.policy",
  "生成服务拒绝了输入内容或参数。": "errors.generationFailure.input",
  "所选音色不存在或不可用。": "errors.generationFailure.voiceNotFound",
  "生成服务拒绝了参考素材。": "errors.generationFailure.reference",
  "生成服务鉴权失败。": "errors.generationFailure.authentication",
  "当前账户没有调用该模型的权限。": "errors.generationFailure.permission",
  "模型账户余额或套餐额度不足。": "errors.generationFailure.quota",
  "模型调用频率或配额受限。": "errors.generationFailure.rateLimit",
  "模型服务繁忙或请求受限。": "errors.generationFailure.rateLimit",
  "生成服务暂时不可用。": "errors.generationFailure.temporary",
  "生成服务未能完成当前操作。": "errors.generationFailure.provider",
  "音频参考不能单独使用，请搭配参考图片。":
    "errors.generationFailure.referenceAudio",
  "供应商拒绝了参考类型或输入组合。":
    "errors.generationFailure.referenceUnsupported",
  "供应商判定参考图片可能包含真人，已拒绝生成。":
    "errors.generationFailure.privacy",
  "供应商判定输入内容涉及敏感信息，已拒绝生成。":
    "errors.generationFailure.sensitiveInput",
  "供应商判定生成内容涉及敏感信息，已拒绝交付。":
    "errors.generationFailure.sensitiveOutput",
  "供应商任务已取消。": "errors.generationFailure.cancelled",
  "供应商任务已过期。": "errors.generationFailure.expired",
  "供应商未找到该任务。": "errors.generationFailure.notFoundTask",
  "生成接口或模型不存在。": "errors.generationFailure.notFoundEndpoint",
  "生成结果下载失败。": "errors.generationFailure.download",
  "生成结果地址解析为非公网地址，下载已停止。": "errors.generationFailure.downloadAddress",
  "生成结果地址无效或指向非公网地址，下载已停止。": "errors.generationFailure.downloadAddress",
  "生成服务任务已失败。": "errors.generationFailure.failed",
  "生成请求的提交结果不明。": "errors.generationFailure.submissionUnknown",
  "生成服务连接超时或中断。": "errors.generationFailure.temporary",
  "生成服务返回了无法识别或不完整的结果。":
    "errors.generationFailure.protocol",
  "字幕文件需使用 UTF-8 编码。":
    "errors.generationFailure.audioSubtitleEncoding",
  "字幕文件需为有效的 SRT，每条字幕需包含“开始 --> 结束”时间行。":
    "errors.generationFailure.audioSubtitleFormat",
  "字幕条目的开始时间必须按顺序递增。":
    "errors.generationFailure.audioSubtitleOrder",
  "字幕条目的结束时间不能早于开始时间。":
    "errors.generationFailure.audioSubtitleRange",
  "字幕时间轴超出视频时长，请改用与该视频对应的 SRT。":
    "errors.generationFailure.audioSubtitleRange",
  "字幕文件只在翻配视频时使用。":
    "errors.generationFailure.audioSubtitleScope",
  "字幕文件需要可拉取的地址，请先配置对象存储后再提交翻配。":
    "errors.generationFailure.audioSubtitleTransport",
  "该任务需要先配置对象存储，方舟只能拉取可访问的地址。":
    "errors.generationFailure.audioStorageRequired",
  "素材上传失败，请检查对象存储配置后重试。":
    "errors.generationFailure.audioStorageUpload",
  "字幕上传失败，请检查对象存储配置后重试。":
    "errors.generationFailure.audioStorageUpload",
  "视频上传失败，请检查对象存储配置后重试。":
    "errors.generationFailure.audioStorageUpload",
  "翻配需要引用一段视频。":
    "errors.generationFailure.audioDubbingSource",
  "音色选择只用于文生音频或参考生音频；翻配沿用原片音色，分轨不选择音色。":
    "errors.generationFailure.audioVoiceScope",
  "可播放配音成片需要引用一段视频，并选择文生音频或参考生音频。":
    "errors.generationFailure.audioOutputVideoScope",
  "可播放配音成片需要引用一段视频。":
    "errors.generationFailure.audioOutputVideoScope",
  "分轨只接收一段音频，不支持视频。":
    "errors.generationFailure.audioSeparationVideo",
};

const BY_CATEGORY: Record<string, MessageKey> = {
  input: "errors.generationFailure.input",
  reference: "errors.generationFailure.reference",
  authentication: "errors.generationFailure.authentication",
  permission: "errors.generationFailure.permission",
  quota: "errors.generationFailure.quota",
  rate_limit: "errors.generationFailure.rateLimit",
  temporary: "errors.generationFailure.temporary",
  submission_unknown: "errors.generationFailure.submissionUnknown",
  local: "errors.generationFailure.local",
  protocol: "errors.generationFailure.protocol",
  provider: "errors.generationFailure.provider",
};

export function generationFailureMessage(
  failure: GenerationFailure,
  t: Translate = defaultTranslate,
): string {
  const capability = capabilityErrorText(failure.message, t);
  if (capability) return capability;
  if (failure.providerCode === "voice_not_found")
    return t("errors.generationFailure.voiceNotFound");
  const exact = BY_MESSAGE[failure.message];
  if (exact) return t(exact);
  if (failure.stage === "download")
    return t("errors.generationFailure.download");
  if (failure.providerStatus === "cancelled")
    return t("errors.generationFailure.cancelled");
  if (failure.providerStatus === "expired")
    return t("errors.generationFailure.expired");
  if (failure.httpStatus === 404)
    return t(
      failure.stage === "poll" || failure.stage === "cancel"
        ? "errors.generationFailure.notFoundTask"
        : "errors.generationFailure.notFoundEndpoint",
    );
  return t(
    BY_CATEGORY[failure.category] ?? "errors.generationFailure.provider",
  );
}
