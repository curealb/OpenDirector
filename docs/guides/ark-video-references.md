# Ark video references / 方舟视频参考

Ark/Seedance video-reference generation sends the selected video as a downloadable
URL with `type=video_url` and `role=reference_video`. Saving a reference in a job
does not by itself prove that the provider received its contents.

For a model that already supports video references:

1. Open **Settings → Model access**, then edit the video service.
2. Expand **Object storage** and enter your own Volcengine TOS Access Key,
   Secret Key, Bucket and Region. These belong to the model connection; they are
   not stored in the project. Access Key and Secret Key are not returned to the browser.
3. Select reference mode, attach the video, and submit. The backend uploads the
   frozen MP4/MOV bytes and sends a one-hour signed URL to Ark.

Text-only and image-to-video generation do not require this storage configuration.
Missing storage is rejected before a generation job is accepted. An upload failure
stops submission; the adapter does not silently fall back to a text-only request.
Recovering an already submitted remote job polls that job without uploading or
submitting its inputs again. This does not add an arbitrary public-URL input or
another storage provider. Keep keys and signed URLs out of shared screenshots and
evidence. A technically successful output still needs creative review.

---

方舟/Seedance 的视频参考生成以 `type=video_url`、`role=reference_video`
发送模型可下载的视频地址。任务保存了参考关系，并不能单独证明视频内容已传给模型。

对于已经支持视频参考的模型：

1. 打开**设置 → 模型接入**，编辑视频服务。
2. 展开**对象存储**，填写你自己的火山引擎 TOS Access Key、Secret Key、Bucket 和 Region。
   这些配置属于模型连接，不保存到工程；Access Key 和 Secret Key 不会返回浏览器。
3. 选择参考模式，添加视频并提交。后端上传任务冻结的 MP4/MOV 字节，再向方舟发送有效期为一小时的签名链接。

文生视频和图生视频无需此存储配置。缺少配置时，在接受生成任务前拒绝；上传失败时停止提交，
不会静默降级为只发文字。恢复已提交的远端任务只查询原任务，不重新上传或提交输入。
本修复没有新增任意公网视频 URL 入口或其他存储提供商。分享截图和证据时不要包含密钥或签名链接。
技术生成成功仍需进行创意效果检查。
