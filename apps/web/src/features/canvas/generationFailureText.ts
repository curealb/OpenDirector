/** Localize persisted generation failures from their stable category and text. */
import type { GenerationFailure } from "../../contracts/generated.ts";
import type { Translate } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import { defaultTranslate } from "../assistant/assistantTranslate.ts";
import { capabilityErrorText } from "../providers/capabilityErrorText.ts";

/**
 * The backend stores Chinese diagnostics in the job record. Known messages map
 * to a specific translation; category and status cover new or provider-defined
 * messages without ever showing Chinese in the English interface.
 */
const BY_MESSAGE: Record<string, MessageKey> = {
  "Harness 未返回可用的生成结果。": "models.harness.generationFailed",
  "当前 Codex 模型不支持图片输入，请在 Codex 中选择支持图片的模型。": "models.harness.referenceImageUnsupported",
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
  "翻配需要引用一段视频，或粘贴方舟可访问的公开视频链接。":
    "errors.generationFailure.audioDubbingSource",
  "连接的视频素材与公开视频链接只能二选一，请移除其中一个。":
    "errors.generationFailure.audioVideoExclusive",
  "视频链接必须是公开的 http(s) 地址。":
    "errors.generationFailure.audioVideoLinkUrl",
  "视频链接不能指向内网或本机地址。":
    "errors.generationFailure.audioVideoLinkUrl",
  "视频链接的域名无法解析，请确认它可以公开访问。":
    "errors.generationFailure.audioVideoLinkUrl",
  "视频链接需为 4 秒至 6 分钟的视频。":
    "errors.generationFailure.audioVideoLinkDuration",
  "视频超过 50 MB，请改用较短的视频或直接上传视频。":
    "errors.generationFailure.audioVideoLinkSize",
  "这个网页视频不支持服务端转存，请改用视频直链或上传视频。":
    "errors.generationFailure.audioVideoLinkUnsupported",
  "视频下载失败，请确认链接公开且可下载。":
    "errors.generationFailure.audioVideoLinkDownload",
  "网页视频需要先配置对象存储转存，或改用视频直链/上传视频。":
    "errors.generationFailure.audioVideoLinkStorage",
  "分轨只接收一段音频，不支持视频链接。":
    "errors.generationFailure.audioSeparationVideo",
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

export function generatedVideoLimitFailure(failure?: GenerationFailure | null) {
  if (failure?.category !== "local" || failure.httpStatus !== 413) return null;
  const details = failure.videoSaveLimit;
  if (!details) {
    const legacy = /^生成视频超限 \/ Generated video exceeds the limit \((\d+) MiB; \d+ bytes\)\.$/.exec(failure.message);
    return legacy ? { kind: "legacy" as const, limit: Number(legacy[1]), bytes: "", size: 0 } : null;
  }
  return {
    kind: details.sizeKind,
    limit: details.limitBytes / (1024 * 1024),
    bytes: new Intl.NumberFormat().format(details.bytes),
    size: Number((details.bytes / (1024 * 1024)).toFixed(2)),
  };
}

export function generationFailureMessage(
  failure: GenerationFailure,
  t: Translate = defaultTranslate,
): string {
  const size = generatedVideoLimitFailure(failure);
  if (size) {
    const key = size.kind === "received" ? "settings.generatedVideoLimitReceived"
      : size.kind === "legacy" ? "settings.generatedVideoLimitLegacy"
      : "settings.generatedVideoLimitFailure";
    return t(key, size);
  }
  const capability = capabilityErrorText(failure.message, t);
  if (capability) return capability;
  if (failure.providerCode === "voice_not_found")
    return t("errors.generationFailure.voiceNotFound");
  if (failure.providerCode === "harness_authentication")
    return t("models.harness.loginExpired");
  if (failure.providerCode === "harness_timeout" || failure.providerCode === "harness_connection_lost")
    return t("errors.tools.error.submissionUnknown");
  if (failure.providerCode === "harness_text_invalid")
    return t("models.harness.invalidText");
  if (failure.providerCode === "harness_image_invalid")
    return t("models.harness.invalidImage");
  if (failure.providerCode === "harness_image_missing")
    return t("models.harness.noImage");
  if (failure.providerCode === "harness_model_unavailable")
    return t("models.harness.reselectModel");
  if (failure.providerCode === "harness_settings_changed")
    return t("models.harness.dispatchReverify");
  if (failure.providerCode === "harness_catalog_timeout")
    return t("models.harness.catalogTimeout");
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
