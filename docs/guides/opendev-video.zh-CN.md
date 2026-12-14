# 使用 OpenDev 生成分镜视频

[English](opendev-video.md)

打开 **设置 → 模型接入 → 视频 → 添加服务**，在 **OpenDev 视频** 中选择 MAGI-2 或 Seedance。填写 OpenDev Credits API Key，选择账号已开通的模型。

| 预设 | 服务地址 | 视频协议 | 模型 ID |
| --- | --- | --- | --- |
| MAGI-2 | `https://api.openai-next.com` | `opendev_magi` | `magi-2` |
| Seedance | `https://api.openai-next.com/seedance/api/v3` | `volcengine` | 示例 `doubao-seedance-2-0-260128`。账号开通的其他 ID 可通过 **手动添加** 填入。 |

回到分镜视频节点，选中已保存的模型，输入提示词后生成。使用 Seedance 纯文生视频时，首尾帧可以留空，分辨率选 **自动**。生成完成后，可在节点中预览，并从版本列表采用视频。

MAGI-2 要求填写提示词，最多 15,000 字。输出为 1080p，时长支持 4–30 秒整数，可选画幅及是否生成音频。在 **参考素材链接** 中，每个文件填写一条无需登录即可读取的公网 HTTPS 链接。最多可加 10 个图片链接、5 个视频链接和 5 个音频链接。链接需在任务运行期间保持可访问。使用本地参考图片时，在 MAGI-2 服务设置中填写 **NextLabs 上传令牌**：这是具有 `works:write` 权限的 NextLabs 个人令牌，与模型 API Key 不同。将图片节点连接至视频节点，填写提示词并生成，OpenDirector 会自动上传图片并提交返回的公网 HTTPS 链接。本地图片和图片链接合计最多 10 张；每张本地图片须为有效的 PNG、JPEG、WebP 或 GIF，大小不超过 30,000,000 字节。本地视频和音频仍需使用公网链接。

NextLabs 上传的图片可通过链接公开访问，通常在 24 小时后清理；原始素材保留在本地工程。上传令牌保存在本机模型凭据中，不进入项目快照或公开模型响应。编辑时留空会保留已保存令牌，勾选 **移除已保存的上传令牌** 可删除它。上传失败会阻止提交视频生成；生成请求被接受后，恢复会查询原任务 ID，不重复上传。上传未确认就中断时，请先检查失败任务，再开始新尝试。

在 NextLabs 创建具有 `works:write` 权限的个人令牌，不要将 OpenDev 模型 API Key 填入此字段。[NextLabs API 文档](https://labs.openai-next.com/v1/openapi.json) 描述了令牌创建接口（`POST /v1/me/tokens`，使用 NextLabs 登录会话鉴权）及申请上传地址、PUT 文件、确认上传的流程。请在应用设置中配置令牌，不要写入工程提示词。

OpenDirector 保存 MAGI-2 的任务 ID 以便继续查询。结果链接过期后，恢复原任务可刷新下载地址。如果提交超时且未返回 ID，请先在 OpenDev 控制台核对原任务，再决定是否重试，因为新提交可能重复计费。OpenDev 的 MAGI-2 文档没有提供远程取消接口。本地停止后，请在服务控制台核对远程任务。

协议查阅于 2026-12-02。[MAGI-2 异步任务](https://labs.openai-next.com/docs/tasks#magi-2) · [输入文件要求](https://labs.openai-next.com/docs/files) · [Seedance 异步任务](https://labs.openai-next.com/docs/tasks#seedance-ark)
