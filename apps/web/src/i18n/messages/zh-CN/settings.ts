/** Settings dialog. Model-service form copy lives in `models.ts` when migrated. */
export const settings = {
  "settings.title": "设置",
  "settings.categories": "设置分类",
  "settings.close": "关闭设置",
  "settings.general": "通用",
  "settings.models": "模型接入",
  "settings.watermark": "去除水印",
  "settings.watermarkHint":
    "关闭服务商模型 AI 生成内容中的可见水印。仅对未来生成内容生效，已生成的素材保留原状。",
  "settings.watermarkSaving": "保存中…",
  "settings.watermarkUnknown": "状态未确认",
  "settings.watermarkOn": "当前：无水印",
  "settings.watermarkOff": "当前：有水印",
  "settings.generatedVideoLimit": "生成视频保存上限",
  "settings.generatedVideoLimitHint": "仅适用于 vLLM-Omni 和 FastH3-Omni 返回的 MP4 原件。保存时请预留约三倍文件大小的磁盘空间。",
  "settings.generatedVideoLimitSize": "{limit} MiB",
  "settings.generatedVideoLimitReceived": "已接收至少 {bytes} 字节，超过 {limit} MiB 的保存上限；成片总大小未知。请在通用设置调高上限后恢复原任务，无需重新生成。",
  "settings.generatedVideoLimitLegacy": "生成视频超过 {limit} MiB 的保存上限。请在通用设置调高上限后恢复原任务，无需重新生成。",
  "settings.generatedVideoLimitFailure": "已知成片大小约 {size} MiB（{bytes} 字节），超过 {limit} MiB 的保存上限。请在通用设置调高上限后恢复此任务，无需重新生成。",
  "settings.generatedVideoLimitOpen": "调整保存上限",
  "settings.generatedVideoLimitResume": "恢复原任务",
  "settings.saveFailed": "设置保存未确认：{reason}",
  "settings.readFailed": "无法读取通用设置。",
  "settings.reload": "重新读取",
  "settings.closeThemeError": "关闭主题提示",
  "settings.watermarkSaveFailed":
    "水印设置保存未确认：{reason} 请核对当前状态后重试。",
  "settings.themeSaveFailed":
    "主题已应用，但无法保存偏好，刷新后可能无法保留本次选择。",
} as const;
