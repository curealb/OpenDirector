# 使用可灵 4.5 Preview、4.0 和 Flash 生成视频

[English](kling-video.md)

## 接入账户

1. 在可灵开发者控制台创建 API Key。账户需有所选可灵型号的调用权限，以及足够的 API 余额或资源包额度。
2. 打开 **设置 → 模型接入 → 视频 → 添加服务**。
3. 选择 **可灵官方视频**。北京服务使用 `https://api-beijing.klingai.com`；国际账户可改用 `https://api-singapore.klingai.com`。切换界面语言不会改变服务地址。
4. 填入 API Key，按需启用 `kling-4.5-preview`、`kling-4.0` 或 `kling-4.0-flash`。
5. 保存服务。需要使用可灵时，在生成模型选择器中明确选择它；添加服务会保留已有模型选择。

支持的型号和输出规格来自内置声明。载入它们不验证密钥，也不提交付费任务。

## 选择输入方式

- 文生视频只填写提示词，不添加图片。
- 首帧生视频选择首尾帧模式，填入首帧槽位。
- 首尾帧生视频选择 `kling-4.5-preview` 或 `kling-4.0`，填入两个槽位。Flash 仅支持首帧。输出画幅由帧图片决定。
- 4.0 和 Flash 的图片参考选择素材参考模式，再添加图片。参考图片约束内容或风格，不代表指定首帧。

使用每张不超过 30 MB 的 JPEG 或 PNG 图片。宽高均需至少 300 像素，比例在 2:5 到 5:2 之间。图片参考模式最多支持十张图片，并受编码后请求大小限制；帧模式支持一张首帧，Preview 和 4.0 额外支持一张可选尾帧。

按型号选择输出规格：

| 型号 | 分辨率 | 整数时长 | 帧输入 |
| --- | --- | --- | --- |
| `kling-4.5-preview` | 480P 样片或 1080P 正片 | 3–45 秒 | 首帧，可选尾帧 |
| `kling-4.0` | 720P 或 1080P | 3–30 秒 | 首帧，可选尾帧 |
| `kling-4.0-flash` | 720P | 3–20 秒 | 仅首帧 |

OpenDirector 对三个型号均默认使用 5 秒，并使用原生音频。视频参考、中间帧、远端主体、音色参考和保留输入视频原声不属于当前支持的输入能力。

## 可灵 4.5 Preview

[文生视频](https://klingai.com/document-api/api/video/4-5-preview/text-to-video)和[首尾帧生成](https://klingai.com/document-api/api/video/4-5-preview/image-to-video)请填写提示词。纯英文最多 52,000 字符，纯非英文最多 22,000 字符，混合文本按比例计算。

可直接生成 1080p，也可先试 480p 样片。保留原连接和 API Key，在生成成功后 14 天内，按可灵返回的截止时间，在生成面板或历史中点击**生成 1080p 正片**。[转正](https://klingai.com/document-api/api/video/4-5-preview/draft-to-video)使用原样片输出编号和原参数，单独计费。正片先作为候选，点击**选用结果**后采用。到期后仍能使用本地已保存的样片。

如果提交超时且没有返回任务 ID，请先向供应商核实。仅在接受可能重复计费时再次点击**生成 1080p 正片**并确认。取消确认会保留原任务，不会再次提交。 如果助手报告提交结果未知，请向供应商核实后在**生成历史**中确认。助手不能代替你授权再次扣费。

如果 Higgsfield Open 转正超时且原请求已保存，请在**生成历史**中点击**继续查询原任务**。OpenDirector 会复用原请求和幂等键。原任务可恢复期间，不提供再次付费转正的入口。

## 查看和恢复结果

在工程中查看任务进度。生成完成后，视频会下载、检查并登记为工程资产和结果候选。采用结果继续遵守已有版本和锁定规则，任务完成不会覆盖更新的编辑。

生成文件的下载和恢复缓存当前限制为 50 MB。即使可灵生成成功，超过此大小的文件也无法保存。下载失败时恢复原任务，不要直接重新生成。

提交超时可能导致接收状态不明，请先核对原任务。本地取消不代表远端已取消或退款。

## 官方接口资料

适配器使用不带 `/v1` 前缀的新版接口和 Bearer API Key 鉴权。在执行前固定本次提交路径并记录到任务中，各路径共用任务查询和工程结果处理。

- [文生视频](https://klingai.com/document-api/api/video/4-0/text-to-video)。
- [图生视频](https://klingai.com/document-api/api/video/4-0/image-to-video)。
- [全能参考生视频](https://klingai.com/document-api/api/video/4-0/video-omni)。
- [Flash 文生视频](https://klingai.com/document-api/api/video/4-0-flash/text-to-video)。
- [Flash 图生视频](https://klingai.com/document-api/api/video/4-0-flash/image-to-video)。
- [Flash 全能参考生视频](https://klingai.com/document-api/api/video/4-0-flash/video-omni)。
- [错误码](https://klingai.com/document-api/api/get-started/error-codes)。
