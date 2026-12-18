# Provider and model icons / 供应商和模型图标

The provider picker and model cards share one organization registry.
Each provider declares its own organization in the preset. Register a unique
two-letter fallback in [modelBrands.json](../../features/providers/modelBrands.json).
The badge policy covers those letters. A missing or failed image shows the letters.

[approved.json](approved.json) lists local images for identifying integrations.
Each entry records the organization, exact file, SHA-256, versioned source,
license, license URL and scope of use. Compare the SVG with the published package after adding a final newline. Review the brand owner's terms separately. The
[LobeHub MIT license](LobeHub-LICENSE.txt) covers the library and grants no
trademark rights. An entry records a project choice for identification only.
It does not establish owner approval or a partnership.

Keep the fallback if the source is uncertain or terms require permission
you lack. Check the [RunningHub terms](https://www.runninghub.cn/protocol),
[MOSS agreement](https://www.moss.cn/page/user-agreement) and
[Atlas Cloud agreement](https://www.atlascloud.ai/model-api-service-agreement)
before adding these marks. Keep private agreements out of Git.

Update NOTICE and bundled license texts when adding sources. Run
`npm run check:brands` and `npm run build`. The gate checks metadata,
file coverage and digests offline. Reviewers assess usage restrictions.
Check the picker in both themes and block an SVG request to test fallback.

供应商列表和模型卡片共用组织清单。每个预设显式指定组织，
在 [modelBrands.json](../../features/providers/modelBrands.json) 登记唯一的双字母缩写。
自有标识策略适用于这些缩写。图片缺失或加载失败时显示缩写。

[approved.json](approved.json) 记录本地图标的组织、文件、SHA-256、带版本的来源、
许可、许可链接和用途。为发布包中的原始 SVG 补齐末尾换行后逐项比对，另行审查品牌方条款。
[LobeHub MIT 许可](LobeHub-LICENSE.txt) 适用于图标库，不授予商标权。
清单仅记录项目为识别接入服务所选的图标，不代表品牌方授权或背书。

来源不明或尚未取得条款要求的许可时保留缩写。引入 RunningHub、MOSS 或
Atlas Cloud 图标前请复核上方对应协议。不要提交私人合同。

新增来源时同步更新 NOTICE 和打包许可。运行 `npm run check:brands` 和
`npm run build`。门禁离线核对元数据、文件和摘要，使用限制由人工审核。
检查深浅主题，并阻断一次 SVG 请求验证缩写回退。

## Hugging Face avatars / Hugging Face 头像

For local models, match the exact organization in the model ID. Check
`https://huggingface.co/api/organizations/{org}/overview` and record the
avatar URL and SHA-256 of the WebP response in
`apps/web/src/assets/huggingface/avatars.json`. Review usage terms
before adding entries. The [MOSS model card](https://huggingface.co/OpenMOSS-Team/MOSS-Image-SFT)
links to the MOSI API platform. The MOSS preset uses the same publisher avatar.
Use scripts/sync-model-logos.py to refresh bundled images. Check each change before updating the digest. MiniMax H3 Lite uses the MiniMaxAI avatar from Hugging Face.
Unverified images fall back to the media icon or provider initials.

本地模型按模型 ID 中的组织名精确匹配。通过上述接口核对头像地址，将地址和
WebP 返回内容的 SHA-256 登记在同一清单中。登记前核对使用条款。
MOSS 模型页链接到 MOSI API 平台，MOSS 预设复用发布组织头像。
通过 scripts/sync-model-logos.py 更新随应用分发的头像，逐项审核后更新摘要。MiniMax H3 Lite 使用 Hugging Face 上的 MiniMaxAI 头像。图片不可用时
显示媒体类型图标或供应商缩写。
